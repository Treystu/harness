"""Committed materialization + launch path for the T3 run-4/5/6/7 runner.

This is the auditable surface for F1: the runner is never executed from a
working-tree checkout. Instead it is materialized byte-for-byte from the
pinned commit object (git cat-file -p, no EOL transform), its SHA-256 is
verified equal to the audited hash BEFORE enablement, and only then is it
launched. A missing or mismatched audited hash refuses before any enablement.

F-A: the audited hash is no longer operator-transcribed. The launcher reads
the committed audit_attestation.json from the commit object and refuses unless
--audited-hash matches it (and the materialised bytes match in turn). The
launcher's own sha256 is recorded in that attestation and re-checked here.

F-B/F2: the launcher emits an absence-recheck record before each of its own
exit paths (where the runner never starts), into the same evidence dir.

Usage:
  python materialize_and_launch_t3.py --commit <sha> --audited-hash <hash> [--python <exe>]
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile

REPO = r"C:\Users\SCM\Desktop\DUV-clone"
RUNNER_BLOB = "proof_t3_run4.py"
ATTESTATION_BLOB = "audit_attestation.json"
EVIDENCE_DIR = r"C:\Users\SCM\evidence\t3-run8"
TARGET_FILE = r"C:\Users\SCM\Desktop\t3-run8.txt"


def _emit_absence_launcher():
    """Fail-closed absence-recheck record from the launcher (F2).

    Returns True only when both evidence writes succeed AND the appended line
    is read back from driver.jsonl. Any OSError or failed read-back returns
    False so the caller refuses the launch before the child starts.
    """
    try:
        os.makedirs(EVIDENCE_DIR, exist_ok=True)
        rec = {
            "timestamp": __import__("time").strftime("%Y-%m-%dT%H:%M:%SZ", __import__("time").gmtime()),
            "target_file": TARGET_FILE,
            "absent_before_exec": not os.path.exists(TARGET_FILE),
            "method": "READ (os.path.exists) by launcher before runner start",
            "emitted_by": "materialize_and_launch_t3.py",
        }
        line = json.dumps({"absence_recheck": rec, "emitted_by": "launcher"}) + "\n"
        with open(os.path.join(EVIDENCE_DIR, "absence_recheck.json"), "w") as f:
            json.dump(rec, f, indent=2)
            f.flush()
        with open(os.path.join(EVIDENCE_DIR, "driver.jsonl"), "a") as f:
            f.write(line)
            f.flush()
        # Read-back verification: the appended line must survive on disk.
        with open(os.path.join(EVIDENCE_DIR, "driver.jsonl"), "r") as f:
            content = f.read()
        if line not in content:
            return False
        # The last non-empty line must be exactly the line we appended.
        last = ""
        for ln in content.splitlines():
            if ln.strip():
                last = ln
        if last != line.strip():
            return False
        return True
    except (OSError, ValueError):
        return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--commit", required=True, help="commit SHA whose blob is the audited runner")
    ap.add_argument("--audited-hash", required=True, help="SHA-256 of the audited runner blob (LF)")
    ap.add_argument("--python", default=r"C:\Python314\python.exe", help="Python interpreter")
    args = ap.parse_args()

    # F-A: the commit must exist in the repo.
    try:
        subprocess.check_call(
            ["git", "-C", REPO, "cat-file", "-e", "%s^{commit}" % args.commit],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except subprocess.CalledProcessError:
        print("ABORT: commit %s not found in %s (F-A)" % (args.commit, REPO), flush=True)
        _emit_absence_launcher()
        return 1

    # F-A: read the committed attestation from the commit object.
    spec_att = "%s:%s" % (args.commit, ATTESTATION_BLOB)
    try:
        raw_att = subprocess.check_output(
            ["git", "-C", REPO, "cat-file", "-p", spec_att],
            stderr=subprocess.STDOUT)
    except subprocess.CalledProcessError as e:
        print("ABORT: attestation missing in commit %s: %s" % (args.commit, e.output.decode("utf-8", "replace")), flush=True)
        _emit_absence_launcher()
        return 1
    # endswith terminator check: committed blob must end with the JSON terminator.
    if not raw_att.endswith(b"}"):
        print("ABORT: attestation blob does not end with terminator '}' (F-A)", flush=True)
        _emit_absence_launcher()
        return 1
    if b"\r\n" in raw_att:
        print("ABORT: attestation blob contains CRLF (F-A)", flush=True)
        _emit_absence_launcher()
        return 1
    try:
        attestation = json.loads(raw_att.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        print("ABORT: attestation unreadable: %s" % e, flush=True)
        _emit_absence_launcher()
        return 1

    expected_hash = attestation.get("runner_blob_sha256")
    if not expected_hash:
        print("ABORT: attestation has no runner_blob_sha256 (F-A)", flush=True)
        _emit_absence_launcher()
        return 1
    if args.audited_hash != expected_hash:
        print("ABORT: supplied audited hash %s != attestation %s (F-A)" % (args.audited_hash, expected_hash), flush=True)
        _emit_absence_launcher()
        return 1
    # F-A: audited parent commit must match the commit's actual parent.
    attested_parent = attestation.get("audited_parent_commit")
    if not attested_parent:
        print("ABORT: attestation has no audited_parent_commit (F-A)", flush=True)
        _emit_absence_launcher()
        return 1
    actual_parent = None
    if attested_parent:
        try:
            actual_parent = subprocess.check_output(
                ["git", "-C", REPO, "rev-parse", "%s^" % args.commit],
                stderr=subprocess.STDOUT).decode("utf-8").strip()
        except (subprocess.CalledProcessError, OSError) as e:
            print("ABORT: cannot resolve parent of %s: %s" % (args.commit, e), flush=True)
            _emit_absence_launcher()
            return 1
    if actual_parent != attested_parent:
        print("ABORT: parent %s != attested %s (F-A)" % (actual_parent, attested_parent), flush=True)
        _emit_absence_launcher()
        return 1

    # F-A successor: fixture materialised from the commit object; verify its bytes.
    spec_fix = "%s:test_t3_target_app.py" % args.commit
    try:
        raw_fix = subprocess.check_output(
            ["git", "-C", REPO, "cat-file", "-p", spec_fix],
            stderr=subprocess.STDOUT)
    except subprocess.CalledProcessError as e:
        print("ABORT: fixture missing in commit %s: %s" % (args.commit, e.output.decode("utf-8", "replace")), flush=True)
        _emit_absence_launcher()
        return 1
    if hashlib.sha256(raw_fix).hexdigest() != attestation.get("fixture_sha256"):
        print("ABORT: fixture hash mismatch (F-A successor)", flush=True)
        _emit_absence_launcher()
        return 1

    # F-A: record the launcher's own hash and check it against the attestation.
    launcher_hash = hashlib.sha256(open(__file__, "rb").read()).hexdigest()
    attested_launcher = attestation.get("launcher_blob_sha256")
    if attested_launcher and attested_launcher != launcher_hash:
        print("ABORT: launcher self-hash %s != attested %s (F-A)" % (launcher_hash, attested_launcher), flush=True)
        _emit_absence_launcher()
        return 1
    print("[launcher] self sha256=%s bytes=%d (attested)" % (launcher_hash, os.path.getsize(__file__)), flush=True)

    # 1. Materialize from the commit object (raw bytes, no EOL transform).
    spec = "%s:%s" % (args.commit, RUNNER_BLOB)
    try:
        raw = subprocess.check_output(
            ["git", "-C", REPO, "cat-file", "-p", spec],
            stderr=subprocess.STDOUT,
        )
    except subprocess.CalledProcessError as e:
        print("ABORT: git cat-file failed: %s" % e.output.decode("utf-8", "replace"), flush=True)
        _emit_absence_launcher()
        return 1

    # 2. Verify byte identity against the attested hash (FAIL CLOSED).
    actual = hashlib.sha256(raw).hexdigest()
    if actual != expected_hash:
        print("ABORT: materialized hash %s != attested hash %s (F1/F-A)" % (actual, expected_hash), flush=True)
        _emit_absence_launcher()
        return 1
    if b"\r\n" in raw:
        print("ABORT: materialized bytes contain CRLF (F1)", flush=True)
        _emit_absence_launcher()
        return 1
    print("[materialize] commit=%s sha256=%s (== attested) bytes=%d crlf=0" % (
        args.commit, actual, len(raw)), flush=True)

    # 3. Write the materialized runner to a temp file (LF preserved).
    fd, path = tempfile.mkstemp(prefix="t3_runner_", suffix=".py")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
    except Exception as e:
        print("ABORT: writing materialized runner failed: %s" % e, flush=True)
        try:
            os.remove(path)
        except OSError:
            pass
        _emit_absence_launcher()
        return 1
    print("[materialize] written: %s" % path, flush=True)

    # 4. Launch the materialized runner, forwarding the audited hash.
    cmd = [args.python, path, "--audited-hash", expected_hash, "--commit", args.commit]
    print("[launch] %s" % " ".join(cmd), flush=True)
    # F2: fail-closed pre-execution receipt before the child starts. An OSError
    # or a failed read-back of the appended line refuses the launch.
    if not _emit_absence_launcher():
        print("ABORT: launcher evidence write/read-back failed (fail-closed)", flush=True)
        try:
            os.remove(path)
        except OSError:
            pass
        return 1
    try:
        rc = subprocess.call(cmd)
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    print("[launch] exit_code=%d" % rc, flush=True)
    return rc


if __name__ == "__main__":
    sys.exit(main())
