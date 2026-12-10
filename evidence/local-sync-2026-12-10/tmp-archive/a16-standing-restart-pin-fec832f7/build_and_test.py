from __future__ import annotations

import difflib
import hashlib
import io
import json
import pathlib
import subprocess
import sys
import tempfile
import zipfile


BASE = "fec832f734744d9f608560d3a770932f72882275"
WATCH = "scripts/windows_freebuff_watch.py"
TESTS = "tests/test_claim_receipt.py"
SUITES = [
    TESTS,
    "tests/test_freebuff_watch.py::Step3OvernightAndStandingTests::test_poll_standing_burndown_restarts_respects_stillness_stop_and_logs_after",
    "tests/test_freebuff_watch.py::Step3OvernightAndStandingTests::test_a_deferred_standing_attempt_is_retried_in_five_minutes_not_twenty",
    "tests/test_freebuff_watch.py::BindBeforeClaimableTests::test_an_unbindable_lane_is_held_by_bind_not_announced",
    "tests/test_freebuff_watch.py::LaunchClaimTests::test_a_complete_launch_mission_carries_the_claim_pin",
]


TEST_CODE = '''
class StandingMissionPinTests(unittest.TestCase):
    paths = ("burndown", "liveness")

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.original, self.original_sha = pinned_home(folder.name, "a" * 40)
        self.adopted, self.adopted_sha = pinned_home(folder.name, "b" * 40)

    def run_at_pin_gate(self, path, watch_home, runner_home, expected_refusal=None):
        class PinAccepted(AssertionError):
            """Stop this test at the boundary before any desktop work."""

        def stop_before_desktop(*args, **kwargs):
            if kwargs.get("step_id") == "claim-pin-verified":
                raise PinAccepted

        audit = Mock()
        audit.append.side_effect = stop_before_desktop
        no_effects = {
            "pause_requested": None,
            "_sync_issue_comments": [],
            "_stop_killswitch_active": False,
            "_standing_lane_still": True,
            "_monitor_enabled": False,
            "require_driver_runtime": None,
            "desktop_idle": True,
            "foreground_blocker": None,
            "guard_approval": None,
            "duty_lanes_pending": {watch.THREAD: 1},
            "lane_liveness": {"state": "idle"},
            "clear_lane_holds": [],
            "heartbeat": None,
            "checkpoint": None,
            "issue_comment": None,
            "_clear_comments_etag": None,
        }
        control = {
            "continuous_burndown": True, "enabled": True,
            "watched_lanes": (watch.THREAD,),
        }
        poll = (watch.poll_standing_burndown_restarts if path == "burndown"
                else watch.poll_lane_liveness_restarts)
        with ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, {
                "LOCALAPPDATA": str(self.root),
                "HARNESS_DRIVER_RUNTIME_ROOT": str(watch_home),
            }))
            for name, value in no_effects.items():
                stack.enter_context(patch.object(watch, name, return_value=value))
            stack.enter_context(patch.object(
                claim_receipt, "__file__", str(runner_home / "scripts" / "claim_receipt.py")))
            stack.enter_context(patch.object(runner, "store_claim_state", return_value=(True, "")))
            stack.enter_context(patch.object(runner, "AuditLog", return_value=audit))
            window = stack.enter_context(patch.object(
                runner, "FreeBuffWindow", side_effect=AssertionError("desktop is outside this test")))
            execute = stack.enter_context(patch.object(watch, "execute", wraps=runner.execute))
            if expected_refusal is None:
                with self.assertRaises(PinAccepted):
                    poll(set(), control=control)
            else:
                self.assertTrue(poll(set(), control=control))
            window.assert_not_called()
            execute.assert_called_once()
            mission = execute.call_args.args[2]
        outcomes = [call.kwargs for call in audit.append.call_args_list
                    if call.kwargs.get("step_id") in ("claim-pin-verified", "claim-pin-refused")]
        self.assertEqual(len(outcomes), 1)
        self.assertEqual(outcomes[0]["state"], expected_refusal or "stamped")
        return mission["pin"]

    def test_both_paths_follow_the_verified_pin_after_adoption(self):
        for path in self.paths:
            with self.subTest(path=path):
                old = self.run_at_pin_gate(path, self.original, self.original)
                new = self.run_at_pin_gate(path, self.adopted, self.adopted)
                self.assertEqual(old["head_sha"], self.original_sha)
                self.assertEqual(new["head_sha"], self.adopted_sha)
                self.assertEqual(new["runtime_home"], str(self.adopted))
                self.assertTrue(new["verified"])

    def test_neither_path_runs_when_only_watch_has_adopted_the_pin(self):
        for path in self.paths:
            with self.subTest(path=path):
                stamp = self.run_at_pin_gate(
                    path, self.adopted, self.original, claim_receipt.PIN_MISMATCH)
                self.assertEqual(stamp["head_sha"], self.adopted_sha)

    def test_neither_path_runs_when_its_home_bytes_fail_verification(self):
        (self.adopted / "scripts" / "windows_freebuff_watch.py").write_text(
            "# changed after pinning\\n", encoding="utf-8")
        for path in self.paths:
            with self.subTest(path=path):
                stamp = self.run_at_pin_gate(
                    path, self.adopted, self.original, claim_receipt.PIN_UNKNOWN)
                self.assertFalse(stamp["verified"])

    def test_neither_path_runs_when_the_runner_pin_is_unreadable(self):
        for path in self.paths:
            with self.subTest(path=path):
                stamp = self.run_at_pin_gate(
                    path, self.adopted, self.root / "missing", claim_receipt.PIN_UNKNOWN)
                self.assertTrue(stamp["verified"])
'''


def git(*args, **kwargs):
    return subprocess.check_output(["git", *args], **kwargs)


def get_blob(name):
    return git("show", f"{BASE}:{name}")


def patched_bytes():
    base_watch = get_blob(WATCH).decode()
    start = base_watch.index("def poll_standing_burndown_restarts(")
    shared = '''def _standing_restart_mission(lane, dispatch, item):
    return {
        "thread": lane,
        "dispatch": dispatch,
        "standing": True,
        "skip_pre_ack": True,
        "phase_timeout": dynamic_phase_timeout(item),
        # The runner independently checks this stamp against its loaded home.
        "pin": claim_receipt.pin_of(runtime_root()),
    }


'''
    updated_watch = base_watch[:start] + shared + base_watch[start:]
    burndown_mission = '''            mission = {
                "thread": lane,
                "dispatch": "standing-7183684276",
                "standing": True,
                "skip_pre_ack": True,
                "phase_timeout": dynamic_phase_timeout(item),
            }'''
    liveness_mission = '''            mission = {"thread": lane, "dispatch": "standing-liveness",
                       "standing": True, "skip_pre_ack": True,
                       "phase_timeout": dynamic_phase_timeout(item)}'''
    assert updated_watch.count(burndown_mission) == updated_watch.count(liveness_mission) == 1
    updated_watch = updated_watch.replace(burndown_mission,
        '            mission = _standing_restart_mission(lane, "standing-7183684276", item)')
    updated_watch = updated_watch.replace(liveness_mission,
        '            mission = _standing_restart_mission(lane, "standing-liveness", item)')
    updated_tests = get_blob(TESTS).decode()
    updated_tests = updated_tests.replace("import json\n", "import json\nimport os\n")
    updated_tests = updated_tests.replace("import unittest\n",
        "import unittest\nfrom contextlib import ExitStack\n")
    updated_tests = updated_tests.replace("from pathlib import Path\n",
        "from pathlib import Path\nfrom unittest.mock import Mock, patch\n")
    updated_tests = updated_tests.replace("from scripts import claim_receipt, driver_runtime_home\n",
        "from scripts import claim_receipt, driver_runtime_home\n"
        "from scripts import windows_freebuff_runner as runner\n"
        "from scripts import windows_freebuff_watch as watch\n")
    guard = '\n\nif __name__ == "__main__":'
    assert updated_tests.count(guard) == 1
    updated_tests = updated_tests.replace(guard, "\n\n" + TEST_CODE.strip("\n") + guard)
    return {WATCH: updated_watch.encode(), TESTS: updated_tests.encode()}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def main():
    base = git("rev-parse", f"{BASE}^{{commit}}").decode().strip()
    assert base == BASE
    data = patched_bytes()
    patch = b"".join(
        "".join(difflib.unified_diff(
            get_blob(name).decode().splitlines(keepends=True),
            new.decode().splitlines(keepends=True),
            f"a/{name}", f"b/{name}",
        )).encode()
        for name, new in data.items()
    )
    if "--export" in sys.argv:
        target = pathlib.Path(__file__).resolve().parent
        (target / "a16-standing-restart-pin.patch").write_bytes(patch)
        manifest = {
            "base": base,
            "patch_sha256": sha(patch),
            "files": {name: {"base_sha256": sha(get_blob(name)), "patched_sha256": sha(new)}
                      for name, new in data.items()},
        }
        (target / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n",
                                             encoding="utf-8")
        print(json.dumps(manifest, indent=2))
    snapshot = pathlib.Path(tempfile.mkdtemp(prefix="a16-"))
    archive = git("archive", "--format=zip", base, "scripts", "harness", "driver_core",
                  "tests", "pyproject.toml")
    archive_root = "\\\\?\\" + str(snapshot) if sys.platform == "win32" else snapshot
    zipfile.ZipFile(io.BytesIO(archive)).extractall(archive_root)
    subprocess.run(["git", "apply", "--check", "-"], cwd=snapshot, input=patch, check=True)
    subprocess.run(["git", "apply", "-"], cwd=snapshot, input=patch, check=True)
    for name, new in data.items():
        applied = (snapshot / name).read_bytes().replace(b"\r\n", b"\n")
        assert applied == new, name
    subprocess.run([sys.executable, "-m", "ruff", "check", "--no-cache", *data],
                   cwd=snapshot, check=True)
    subprocess.run([sys.executable, "-m", "pytest", "-q", *SUITES], cwd=snapshot, check=True)


if __name__ == "__main__":
    main()

