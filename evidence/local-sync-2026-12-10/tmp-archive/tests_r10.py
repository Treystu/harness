"""Append the R10 shim-adoption tests to tests/test_laptop_driver_ctl.py."""
import pathlib

p = pathlib.Path("C:/Users/SCM/Documents/GitHub/Harness-laptop-vision-20261122/tests/test_laptop_driver_ctl.py")
s = p.read_text(encoding="utf-8")
assert "class ShimAdoptionTests" not in s

TESTS = '''

class ShimAdoptionTests(unittest.TestCase):
    """R10: adopting a pin must carry the file the scheduler actually runs.

    Measured 2026-11-30: the merged pin was adopted into the runtime home while
    ``~/.harness/driver-watch/run-watch.py`` was still the previous build. The
    cure ran in tests and in the pinned home, the scheduled task kept executing
    old code, the log said ``tick ok``, ``consecutive_failures`` stayed 0 - the
    R8 shape, in the one file that decides what runs. These pin the proof and
    the refusal.
    """

    REPO = str(Path(laptop_driver_ctl.__file__).resolve().parents[1])

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="harness-shim-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.watch = Path(self.tmp) / "driver-watch"
        self.watch.mkdir(parents=True, exist_ok=True)
        patcher = patch.dict(os.environ, {
            "HARNESS_DRIVER_WATCH_DIR": str(self.watch),
            "HARNESS_DRIVER_RUNTIME_HOME": str(self.watch / "runtime"),
            "HARNESS_DRIVER_WATCH_NO_ALERT": "1",
            "HARNESS_DRIVER_LOG_PATH": str(Path(self.tmp) / "watch.log"),
        })
        patcher.start()
        self.addCleanup(patcher.stop)

    def _namespace(self, task=None):
        namespace = {"__name__": "run_watch_shim_probe"}
        exec(compile(laptop_driver_ctl._RUN_WATCH_PY, "run-watch.py", "exec"), namespace)
        if task is not None:
            namespace["_task_entry"] = lambda: task
        return namespace

    def _install_shim(self, namespace):
        (self.watch / "run-watch.py").write_text(
            namespace["_pinned_shim_templates"](self.REPO)[0], encoding="utf-8")

    FOUND_TASK = ("found", 'Task To Run: wscript.exe //B //Nologo "C:\\\\Users\\\\x\\\\watch-hidden.vbs"')

    def test_a_matching_shim_is_left_alone(self):
        namespace = self._namespace(task=self.FOUND_TASK)
        self._install_shim(namespace)
        before = (self.watch / "run-watch.py").read_text(encoding="utf-8")
        verdict = namespace["_ensure_shim"]("a" * 40, self.REPO)
        self.assertEqual(verdict["state"], "match")
        self.assertEqual(verdict["found_sha"], verdict["expected_sha"])
        self.assertEqual((self.watch / "run-watch.py").read_text(encoding="utf-8"), before)
        self.assertTrue(verdict["reap_present"])

    def test_a_drifted_shim_is_replaced_from_the_pin(self):
        namespace = self._namespace(task=self.FOUND_TASK)
        (self.watch / "run-watch.py").write_text("# the previous build\\n", encoding="utf-8")
        verdict = namespace["_ensure_shim"]("b" * 40, self.REPO)
        self.assertEqual(verdict["state"], "repaired")
        self.assertIn("shim", verdict["repaired"])
        self.assertEqual(verdict["found_sha"], verdict["expected_sha"])
        installed = (self.watch / "run-watch.py").read_text(encoding="utf-8")
        self.assertIn("_holder_stamp", installed)
        self.assertIn("tick-wedged", installed)
        self.assertIn("_ensure_shim", installed)

    def test_a_missing_shim_is_installed(self):
        namespace = self._namespace(task=self.FOUND_TASK)
        verdict = namespace["_ensure_shim"]("c" * 40, self.REPO)
        self.assertEqual(verdict["state"], "repaired")
        self.assertTrue((self.watch / "run-watch.py").is_file())

    def test_a_shim_that_cannot_be_rewritten_is_a_named_failure(self):
        namespace = self._namespace(task=self.FOUND_TASK)
        (self.watch / "run-watch.py").mkdir()
        verdict = namespace["_ensure_shim"]("d" * 40, self.REPO)
        self.assertEqual(verdict["state"], "failed")
        self.assertIn("could not be rewritten", verdict["detail"])
        self.assertIn("expected_sha", verdict)
        self.assertIn("found_sha", verdict)

    def test_a_missing_task_is_a_named_failure(self):
        namespace = self._namespace(task=("missing", "ERROR: The system cannot find the file specified."))
        self._install_shim(namespace)
        verdict = namespace["_ensure_shim"]("e" * 40, self.REPO)
        self.assertEqual(verdict["state"], "failed")
        self.assertIn("cannot be verified", verdict["detail"])
        self.assertIn("missing", verdict["detail"])

    def test_a_task_that_runs_something_else_is_a_named_failure(self):
        namespace = self._namespace(task=("found", "Task To Run: powershell.exe -File other.ps1"))
        self._install_shim(namespace)
        verdict = namespace["_ensure_shim"]("f" * 40, self.REPO)
        self.assertEqual(verdict["state"], "failed")
        self.assertIn("runs something else", verdict["detail"])
        self.assertIn("other.ps1", verdict["task_entry"])

    def test_a_shim_without_the_reap_fails_even_when_the_hash_matches(self):
        namespace = self._namespace(task=self.FOUND_TASK)
        self._install_shim(namespace)
        namespace["SHIM_REQUIRED_MARKERS"] = ("marker-the-deployed-shim-cannot-carry",)
        verdict = namespace["_ensure_shim"]("0" * 40, self.REPO)
        self.assertEqual(verdict["state"], "failed")
        self.assertIn("carries no reap", verdict["detail"])

    def test_the_platform_without_a_task_is_not_a_failure(self):
        namespace = self._namespace(task=("platform", "no scheduled task here"))
        self._install_shim(namespace)
        self.assertEqual(namespace["_ensure_shim"]("1" * 40, self.REPO)["state"], "match")

    def test_the_pinned_templates_carry_the_reap(self):
        namespace = self._namespace()
        shim, launcher, detail = namespace["_pinned_shim_templates"](self.REPO)
        self.assertEqual(detail, "")
        self.assertIn("_holder_stamp", shim)
        self.assertIn("tick-reaped", shim)
        self.assertIn("run-watch.py", launcher)

    def test_the_tick_counts_a_shim_failure_and_writes_its_evidence(self):
        (self.watch / "control.json").write_text(json.dumps({
            "enabled": True, "paused": False, "driver_root": self.REPO,
        }), encoding="utf-8")
        (self.watch / "status.json").write_text(json.dumps({
            "consecutive_failures": 2,
        }), encoding="utf-8")
        (self.watch / "run-watch.py").mkdir()
        namespace = self._namespace()
        exit_code = namespace["run_tick"](force=True, echo=False)
        self.assertEqual(exit_code, 3)
        status = json.loads((self.watch / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(status["state"], "error")
        self.assertEqual(status["exit_code"], 3)
        self.assertEqual(status["consecutive_failures"], 3)
        self.assertEqual(status["shim_state"], "failed")
        self.assertTrue(status["shim_detail"])
        records = sorted(self.watch.glob("tick-shim-drift-*.json"))
        self.assertEqual(len(records), 1)
        evidence = json.loads(records[0].read_text(encoding="utf-8"))
        for field in ("pid", "expected_sha", "found_sha", "source", "bound_seconds", "detail"):
            self.assertIn(field, evidence)
        self.assertEqual(evidence["source"], "installed-file")
        self.assertEqual(evidence["bound_seconds"], namespace["SHIM_DRIFT_BOUND_SECONDS"])
'''

p.write_text(s.rstrip() + TESTS, encoding="utf-8")
print("appended", len(TESTS.splitlines()), "lines")
