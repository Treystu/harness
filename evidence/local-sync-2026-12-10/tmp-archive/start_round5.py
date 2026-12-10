"""Launch SCMessenger round5 audit as a detached process."""
import subprocess
import sys
from pathlib import Path

out = Path(r"C:\Users\SCM\Documents\GitHub\Harness\tmp\round5_stdout.log")
err = Path(r"C:\Users\SCM\Documents\GitHub\Harness\tmp\round5_stderr.log")
cmd = [sys.executable, r"C:\Users\SCM\Documents\GitHub\Harness\tmp\run_scm_round5.py"]
p = subprocess.Popen(
    cmd,
    cwd=r"C:\Users\SCM\Documents\GitHub\Harness",
    stdout=open(out, "w", encoding="utf-8"),
    stderr=open(err, "w", encoding="utf-8"),
    creationflags=0x00000008,  # DETACHED_PROCESS
)
print(f"started pid={p.pid}")
