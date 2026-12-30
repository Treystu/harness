"""Native isolated Windows Job tests; never arm the installed watcher."""
import json
import os
import subprocess
import sys
import time
import unittest

from driver_core import process

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@unittest.skipUnless(os.name == "nt", "Windows Job lifetime containment")
class WatchLifetimeTests(unittest.TestCase):
    def launch(self):
        code = ("import json,subprocess,sys,time; from driver_core import process; "
                "r=process.begin_watch_lifetime(); print(json.dumps(r),flush=True); "
                "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'],"
                "creationflags=subprocess.DETACHED_PROCESS|subprocess.CREATE_NEW_PROCESS_GROUP,"
                "stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);"
                "print(p.pid,flush=True);time.sleep(60)")
        child = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True,
                                 creationflags=subprocess.CREATE_NO_WINDOW, cwd=REPO_ROOT)
        self.addCleanup(child.stdout.close)
        self.addCleanup(child.stderr.close)

        def cleanup():
            if child.poll() is None:
                child.kill()
            child.wait(timeout=10)
        self.addCleanup(cleanup)
        line = child.stdout.readline()
        self.assertTrue(line, child.stderr.read() if child.poll() is not None else "no lifetime record")
        record = json.loads(line)
        descendant = int(child.stdout.readline())
        return child, record, descendant

    def test_stop_proves_the_job_empty_including_detached_descendants(self):
        child, record, descendant = self.launch()
        result = process.stop_watch_lifetime(record)
        self.assertTrue(result["verified"], result)
        self.assertEqual(result["active_processes"], 0)
        child.wait(timeout=10)
        self.assertIs(process.process_absence(descendant), True)

    def test_root_exit_closes_the_job_and_kills_a_detached_descendant(self):
        child, record, descendant = self.launch()
        child.kill()
        child.wait(timeout=10)
        deadline = time.monotonic() + 5
        while True:
            status = process.watch_lifetime_status(record)
            if status["verified"] or time.monotonic() >= deadline:
                break
            time.sleep(0.01)
        self.assertTrue(status["verified"], status)
        self.assertIs(process.process_absence(descendant), True)

    def test_a_different_job_name_cannot_stop_the_root_or_the_other_job(self):
        first, record, _ = self.launch()
        second, other, _ = self.launch()
        wrong = dict(record, job_name=other["job_name"])
        result = process.stop_watch_lifetime(wrong)
        self.assertFalse(result["verified"])
        self.assertIsNone(first.poll())
        self.assertIsNone(second.poll())
        self.assertTrue(process.stop_watch_lifetime(record)["verified"])
        self.assertTrue(process.stop_watch_lifetime(other)["verified"])

    def test_a_wrong_root_birth_identity_is_refused(self):
        child, record, _ = self.launch()
        result = process.stop_watch_lifetime(dict(record, identity="windows:1"))
        self.assertFalse(result["verified"])
        self.assertIsNone(child.poll())
        self.assertTrue(process.stop_watch_lifetime(record)["verified"])

    def test_existing_job_name_is_rejected_before_assignment(self):
        code = ("from driver_core import process;from driver_core.errors import OsalError;"
                "from unittest.mock import patch;from types import SimpleNamespace;"
                "r=process.begin_watch_lifetime();"
                "token=r['job_name'].rsplit('-',1)[1];"
                "exec(\"with patch('uuid.uuid4', return_value=SimpleNamespace(hex=token)):\\n"
                " try: process.begin_watch_lifetime()\\n"
                " except OsalError: print('collision-refused',flush=True)\")")
        result = subprocess.run([sys.executable, "-c", code], capture_output=True,
                                text=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW,
                                cwd=REPO_ROOT)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "collision-refused")

    def test_job_stops_a_descendant_that_is_still_spawning_children(self):
        code = ("import json,subprocess,sys,time;from driver_core import process;"
                "r=process.begin_watch_lifetime();"
                "spawner=\"import subprocess,sys,time; \\nwhile True:\\n "
                "subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'],"
                "creationflags=subprocess.DETACHED_PROCESS,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);time.sleep(.01)\";"
                "p=subprocess.Popen([sys.executable,'-c',spawner]);"
                "time.sleep(.15);assert p.poll() is None;assert len(process.process_tree(p.pid))>1;"
                "print(json.dumps(r),flush=True);time.sleep(60)")
        child = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True, creationflags=subprocess.CREATE_NO_WINDOW,
                                 cwd=REPO_ROOT)
        try:
            record = json.loads(child.stdout.readline())
            result = process.stop_watch_lifetime(record)
            self.assertTrue(result["verified"], result)
            self.assertEqual(result["active_processes"], 0)
            child.wait(timeout=10)
        finally:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=10)
            child.stdout.close()
            child.stderr.close()

    def test_breakaway_is_not_permitted(self):
        code = ("import subprocess,sys;from driver_core import process;process.begin_watch_lifetime();"
                "exec(\"try:\\n subprocess.Popen([sys.executable,'-c','pass'],creationflags=0x01000000)\\n"
                "except OSError: print('breakaway-refused',flush=True)\")")
        result = subprocess.run([sys.executable, "-c", code], capture_output=True,
                                text=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW,
                                cwd=REPO_ROOT)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "breakaway-refused")
