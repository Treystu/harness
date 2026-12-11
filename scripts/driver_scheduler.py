"""Prove the scheduled task runs the adopted pin, or say so by name (R10).

Measured 2026-11-30: the merged pin was adopted into the runtime home and
verified while ``~/.harness/driver-watch/run-watch.py`` - the file the
``HarnessLaptopDriverWatch`` task actually executes - was still the previous
build and carried no reap at all. Every surface read healthy: the log said
``tick ok sha=d2912414``, the store was pinned, ``consecutive_failures`` stayed
0, and the merged cure ran only in tests and in the pinned home. A manual
``install_laptop_watch`` was the only thing that made it real, which is not a
deploy.

This module is the authority for that proof. It is pinned code - the tick
imports it from the runtime home - so it runs even when the installed shim
predates this check, which is what lets adoption repair the shim by itself.

The contract:

- the shim and launcher are read from ``harness/laptop_driver_ctl.py`` at the
  driver checkout's HEAD, the commit the pin names, by ``ast`` parsing (the ctl
  module is never imported into the watch process);
- the installed shim is hashed newline-normalised against that template, must
  call the installed shim from the launcher, and must carry the reap markers -
  a shim that lost the cure is drift even when its hash matches;
- the scheduled task's own action is read from the scheduler and must launch the
  launcher (or the shim), not something else;
- a mismatch is rewritten atomically from the pinned templates and re-verified;
- where the proof cannot be made the caller gets ``state: "failed"`` with
  ``expected_sha``, ``found_sha``, ``source``, ``bound_seconds`` and the task
  entry, so the tick can record a named failure and count it. There is no
  skip-and-continue path.
"""
from __future__ import annotations

import argparse  # noqa: F401  (kept so the pinned home's imports stay complete)
import ast
import hashlib
import json
import os
from pathlib import Path
from driver_core import osal as driver_osal
import subprocess
from datetime import datetime, timezone

WATCH_TASK_NAME = "HarnessLaptopDriverWatch"
SHIM_DRIFT_BOUND_SECONDS = 1200
SHIM_REQUIRED_MARKERS = ("_holder_stamp", "tick-reaped", "tick-wedged")
DEFAULT_WATCH_DIR = Path.home() / ".harness" / "driver-watch"


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_text(text: str) -> str:
    """Hash that ignores line-ending shape: the shim is written and read twice."""
    crlf = chr(13) + chr(10)
    normalized = text.replace(crlf, chr(10)).replace(chr(13), chr(10))
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def text_of(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def write_text_atomic(path: Path, text: str) -> None:
    """Write the scheduler record through the shared atomic writer (K7)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    driver_osal.atomic_write(str(path), text, backup=False)


def template_value(source: str, name: str) -> str:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return ""
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id == name:
                try:
                    value = ast.literal_eval(node.value)
                except (ValueError, SyntaxError):
                    return ""
                return value if isinstance(value, str) else ""
    return ""


def installed_pythonw(vbs_path: Path, control_path: Path | None = None) -> str:
    """The interpreter the installed launcher already uses, so repair keeps it."""
    text = text_of(vbs_path)
    marker = 'q & "'
    start = text.find(marker)
    if start != -1:
        start += len(marker)
        end = text.find('"', start)
        if end > start:
            return text[start:end]
    if control_path is not None:
        try:
            control = json.loads(control_path.read_text(encoding="utf-8"))
            return str(control.get("python") or "")
        except (OSError, ValueError):
            return ""
    return ""


def launcher_calls_shim(launcher_text: str, shim_path: Path) -> bool:
    """Whether the installed launcher starts *this* shim, whatever separator.

    The vbs is a Windows file and builds the path with backslashes; a checkout
    and a test root on POSIX spell the same path with slashes, so the two are
    compared flat rather than literally (measured: CircleCI ubuntu, 2026-11-30,
    two tests reported ``repaired`` for a shim that matched).
    """
    flat_text = launcher_text.replace(chr(92), "/")
    flat_shim = str(shim_path).replace(chr(92), "/")
    return flat_shim in flat_text


def shim_templates(driver_root: str, watch_dir: Path,
                   control_path: Path | None = None) -> tuple[str, str, str]:
    """``(shim_source, launcher_source, detail)`` the pin installs."""
    path = Path(str(driver_root)) / "harness" / "laptop_driver_ctl.py"
    source = text_of(path)
    if not source:
        return "", "", f"cannot read the pinned shim templates at {path}"
    shim = template_value(source, "_RUN_WATCH_PY")
    vbs = template_value(source, "_WATCH_HIDDEN_VBS")
    if not shim:
        return "", "", f"{path} carries no _RUN_WATCH_PY"
    if not vbs:
        return "", "", f"{path} carries no _WATCH_HIDDEN_VBS"
    pythonw = installed_pythonw(watch_dir / "watch-hidden.vbs", control_path) or "pythonw.exe"
    try:
        launcher = vbs.format(watch_dir=watch_dir, pythonw=pythonw)
    except (KeyError, IndexError, ValueError):
        return "", "", f"{path} carries an unusable _WATCH_HIDDEN_VBS"
    return shim, launcher, ""


def task_entry(task_name: str = WATCH_TASK_NAME) -> tuple[str, str]:
    """``("found"|"missing"|"error"|"unreadable"|"platform", entry-or-reason)``."""
    if os.name != "nt":
        return "platform", "the scheduled task is a Windows launcher; nothing to verify here"
    kwargs = {"capture_output": True, "text": True, "timeout": 30, "check": False}
    create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if create_no_window:
        kwargs["creationflags"] = create_no_window
    try:
        result = subprocess.run(
            ["schtasks.exe", "/query", "/tn", task_name, "/fo", "LIST", "/v"], **kwargs)
    except (OSError, subprocess.SubprocessError) as exc:
        return "error", f"{type(exc).__name__}: {exc}"
    output = (result.stdout or "") + (result.stderr or "")
    if result.returncode != 0:
        first = output.strip().splitlines()[0] if output.strip() else "schtasks refused the query"
        return "missing", first[:200]
    for line in output.splitlines():
        lowered = line.lower()
        if "watch-hidden.vbs" in lowered or "run-watch.py" in lowered:
            return "found", line.strip()[:400]
    return "unreadable", output.strip()[:400]


def record(kind: str, watch_dir: Path, payload: dict) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    path = watch_dir / f"tick-shim-{kind}-{stamp}-{os.getpid()}.json"
    try:
        write_text_atomic(path, json.dumps(payload, indent=2, sort_keys=True) + "\n")
    except (OSError, driver_osal.OsalError):
        return ""
    return path.name


def ensure_shim(*, watch_dir: Path, driver_root: str, sha: str,
                task_name: str = WATCH_TASK_NAME,
                bound_seconds: int = SHIM_DRIFT_BOUND_SECONDS,
                task_reader=None, markers=None) -> dict:
    """Verify the scheduler runs the adopted pin, repairing the installed files."""
    watch_dir = Path(watch_dir)
    shim_path = watch_dir / "run-watch.py"
    vbs_path = watch_dir / "watch-hidden.vbs"
    control_path = watch_dir / "control.json"
    expected, launcher, detail = shim_templates(driver_root, watch_dir, control_path)
    found = text_of(shim_path)
    required = tuple(markers or SHIM_REQUIRED_MARKERS)
    read_task = task_reader or (lambda: task_entry(task_name))
    verdict = {
        "state": "match",
        "pin": str(sha or ""),
        "shim": str(shim_path),
        "vbs": str(vbs_path),
        "expected_sha": sha256_text(expected) if expected else "",
        "found_sha": sha256_text(found) if found else "",
        "source": "installed-file",
        "bound_seconds": bound_seconds,
        "reap_present": bool(found) and all(m in found for m in required),
        "at": _utc_now(),
        "pid": os.getpid(),
        "repaired": [],
        "detail": "",
        "task_state": "",
        "task_entry": "",
    }
    if not expected:
        verdict.update(state="failed", detail=detail or "the pinned checkout carries no shim template")
        return verdict
    if verdict["found_sha"] != verdict["expected_sha"]:
        try:
            write_text_atomic(shim_path, expected)
        except (OSError, driver_osal.OsalError) as exc:
            verdict.update(
                state="failed",
                detail=(f"installed shim {verdict['found_sha'][:12] or 'missing'} != pin "
                        f"{verdict['expected_sha'][:12]} and it could not be rewritten: "
                        f"{type(exc).__name__}: {exc}"))
            return verdict
        verdict["repaired"].append("shim")
        found = text_of(shim_path)
        verdict["found_sha"] = sha256_text(found) if found else ""
        verdict["reap_present"] = bool(found) and all(m in found for m in required)
    if launcher and not launcher_calls_shim(text_of(vbs_path), shim_path):
        try:
            write_text_atomic(vbs_path, launcher)
        except (OSError, driver_osal.OsalError) as exc:
            verdict.update(
                state="failed",
                detail=(f"the task's launcher does not call {shim_path.name} and could not be "
                        f"rewritten: {type(exc).__name__}: {exc}"))
            return verdict
        verdict["repaired"].append("vbs")
    task_state, entry = read_task()
    verdict["task_state"] = task_state
    verdict["task_entry"] = entry
    if verdict["repaired"]:
        verdict["state"] = "repaired"
        verdict["detail"] = ("repaired " + ", ".join(verdict["repaired"]) +
                             f" from pin {str(sha)[:12]}")
    if verdict["found_sha"] != verdict["expected_sha"]:
        verdict.update(
            state="failed",
            detail=(f"installed shim {verdict['found_sha'][:12] or 'missing'} != pin "
                    f"{verdict['expected_sha'][:12]} after repair"))
        return verdict
    if not verdict["reap_present"]:
        verdict.update(state="failed",
                       detail="the installed shim carries no reap (" +
                              ", ".join(required) + ")")
        return verdict
    if task_state in ("missing", "error", "unreadable"):
        verdict.update(state="failed",
                       detail=f"the scheduled task cannot be verified ({task_state}): {entry}")
        return verdict
    if task_state == "found":
        lowered = entry.lower()
        if "watch-hidden.vbs" not in lowered and "run-watch.py" not in lowered:
            verdict.update(state="failed",
                           detail=f"the scheduled task runs something else: {entry}")
    return verdict


def git_head(driver_root: str) -> str:
    kwargs = {"capture_output": True, "text": True, "timeout": 5, "check": False}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    try:
        result = subprocess.run(["git", "rev-parse", "HEAD"], cwd=driver_root, **kwargs)
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def driver_root_from_environment() -> str:
    """The checkout this tick runs from, as the shim or control.json names it."""
    explicit = os.environ.get("HARNESS_DRIVER_DRIVER_ROOT", "").strip()
    if explicit:
        return explicit
    control_file = os.environ.get("HARNESS_DRIVER_CONTROL_FILE", "").strip()
    if control_file:
        try:
            control = json.loads(Path(control_file).read_text(encoding="utf-8"))
            return str(control.get("driver_root") or "")
        except (OSError, ValueError):
            return ""
    return ""


def watch_dir_from_environment() -> Path:
    raw = os.environ.get("HARNESS_DRIVER_WATCH_DIR", "").strip()
    return Path(raw) if raw else DEFAULT_WATCH_DIR


def main() -> int:
    parser = argparse.ArgumentParser(description="Prove the scheduler runs the pinned driver")
    parser.add_argument("--driver-root", default="")
    parser.add_argument("--sha", default="")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    watch_dir = watch_dir_from_environment()
    driver_root = args.driver_root or driver_root_from_environment()
    sha = args.sha or git_head(driver_root)
    verdict = ensure_shim(watch_dir=watch_dir, driver_root=driver_root, sha=sha)
    if verdict.get("state") in ("repaired", "failed"):
        record("drift" if verdict["state"] == "failed" else "repaired", watch_dir, verdict)
    if args.json:
        print(json.dumps(verdict, indent=2, sort_keys=True))
    else:
        print(f"{verdict['state']}: {verdict.get('detail') or 'the scheduler runs the pin'} "
              f"(expected {verdict['expected_sha'][:12] or '-'}, found {verdict['found_sha'][:12] or '-'})")
    return 3 if verdict.get("state") == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
