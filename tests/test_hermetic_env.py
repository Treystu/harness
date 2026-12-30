"""scripts/hermetic-env.sh: temp scratch must live outside any Git tree.

The first version of the wrapper put TMPDIR at "$ROOT/.hermetic/tmp", inside
the checkout. An empty fixture created under TMPDIR then discovered the
checkout as an ancestor repository, so `git rev-parse --show-toplevel` in the
fixture returned the harness root. These tests run the wrapper and check both
the TMPDIR location and that Git discovery inside an empty fixture finds no
repository.
"""
import os
import shutil
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "hermetic-env.sh")


class HermeticEnvScratchTests(unittest.TestCase):
    def setUp(self):
        self.bash = shutil.which("bash")
        if not self.bash:
            self.skipTest("bash not available")

    def _run(self, script, shell_body):
        proc = subprocess.run(
            [self.bash, script, ROOT, "--", self.bash, "-c", shell_body],
            capture_output=True, text=True, timeout=180)
        return proc

    def test_tmpdir_is_outside_the_checkout(self):
        proc = self._run(SCRIPT, 'printf "%s" "$TMPDIR"')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        tmpdir = proc.stdout.strip().replace("\\", "/")
        root = ROOT.replace("\\", "/")
        self.assertTrue(tmpdir, "wrapper set no TMPDIR")
        self.assertFalse(
            tmpdir.lower().startswith(root.lower() + "/"),
            f"TMPDIR {tmpdir} is inside the checkout {root}")

    def test_empty_fixture_does_not_discover_the_repo(self):
        body = (
            'd="$(mktemp -d)"; cd "$d"; '
            'if git rev-parse --show-toplevel >/tmp/hermetic-top.$$ 2>/dev/null; '
            'then cat /tmp/hermetic-top.$$; rm -f /tmp/hermetic-top.$$; exit 1; '
            'else echo NO-REPO; fi; rm -rf "$d"')
        proc = self._run(SCRIPT, body)
        self.assertEqual(proc.returncode, 0,
                         f"git discovered a repo from an empty fixture: "
                         f"{proc.stdout} {proc.stderr}")
        self.assertIn("NO-REPO", proc.stdout)

    def test_the_wrapper_keeps_the_ledger_and_home_under_hermetic(self):
        body = 'printf "%s\\n%s" "$HOME" "$HARNESS_LEDGER"'
        proc = self._run(SCRIPT, body)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        lines = proc.stdout.strip().splitlines()
        hermetic = os.path.join(ROOT, ".hermetic").replace("\\", "/")
        self.assertTrue(lines[0].replace("\\", "/").startswith(hermetic))
        self.assertTrue(lines[1].replace("\\", "/").startswith(hermetic))


if __name__ == "__main__":
    unittest.main()
