"""Insert the R10 shim-adoption helpers into _RUN_WATCH_PY's source module."""
import pathlib

REPO = pathlib.Path("C:/Users/SCM/Documents/GitHub/Harness-laptop-vision-20261122")
p = REPO / "harness" / "laptop_driver_ctl.py"
s = p.read_text(encoding="utf-8")

ANCHOR = "def _dispatch_issue(control: dict) -> str:"
assert s.count(ANCHOR) == 1, "anchor missing or duplicated"
assert "def _ensure_shim(" not in s, "helpers already inserted"

BLOCK = r'''def _sha256_text(text: str) -> str:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _text_of(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _template_value(source: str, name: str) -> str:
    # The scheduler's templates are read from the pinned ctl module's *source*,
    # never by importing it: the watch must not run ctl code in its own process.
    import ast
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


def _installed_pythonw() -> str:
    text = _text_of(VBS_PATH)
    marker = 'q & "'
    start = text.find(marker)
    if start != -1:
        start += len(marker)
        end = text.find('"', start)
        if end > start:
            return text[start:end]
    try:
        control = json.loads(CONTROL_PATH.read_text(encoding="utf-8"))
        return str(control.get("python") or "")
    except (OSError, ValueError):
        return ""


def _pinned_shim_templates(driver_root: str) -> tuple[str, str, str]:
    # What the scheduled task should run, read from the same commit the pin
    # names: "the pin" and "the shim" are one read, so a stale shim is drift by
    # construction rather than something a human has to notice.
    path = Path(str(driver_root)) / "harness" / "laptop_driver_ctl.py"
    source = _text_of(path)
    if not source:
        return "", "", f"cannot read the pinned shim templates at {path}"
    shim = _template_value(source, "_RUN_WATCH_PY")
    vbs = _template_value(source, "_WATCH_HIDDEN_VBS")
    if not shim:
        return "", "", f"{path} carries no _RUN_WATCH_PY"
    if not vbs:
        return "", "", f"{path} carries no _WATCH_HIDDEN_VBS"
    try:
        launcher = vbs.format(watch_dir=WATCH_DIR, pythonw=_installed_pythonw() or "pythonw.exe")
    except (KeyError, IndexError, ValueError):
        return "", "", f"{path} carries an unusable _WATCH_HIDDEN_VBS"
    return shim, launcher, ""


def _task_entry() -> tuple[str, str]:
    # ("found"|"missing"|"error"|"unreadable"|"platform", the entry or the reason)
    if os.name != "nt":
        return "platform", "the scheduled task is a Windows launcher; nothing to verify here"
    kwargs = {"capture_output": True, "text": True, "timeout": 30, "check": False}
    create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if create_no_window:
        kwargs["creationflags"] = create_no_window
    try:
        result = subprocess.run(["schtasks.exe", "/query", "/tn", WATCH_TASK_NAME,
                                 "/fo", "LIST", "/v"], **kwargs)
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


def _record_shim_evidence(kind: str, record: dict) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    path = WATCH_DIR / f"tick-shim-{kind}-{stamp}-{os.getpid()}.json"
    try:
        _atomic_write_json(path, record)
    except OSError:
        return ""
    return path.name


def _ensure_shim(sha: str, driver_root: str) -> dict:
    # R10: adoption carries the shim. Measured 2026-11-30, a merged pin was
    # adopted into the runtime home while run-watch.py on disk was still the
    # previous build: the merged cure ran in tests and in the pinned home, the
    # scheduler kept executing old code, and every surface read healthy.
    expected, launcher, detail = _pinned_shim_templates(driver_root)
    found = _text_of(SHIM_PATH)
    verdict = {
        "state": "match",
        "pin": str(sha or ""),
        "shim": str(SHIM_PATH),
        "vbs": str(VBS_PATH),
        "expected_sha": _sha256_text(expected) if expected else "",
        "found_sha": _sha256_text(found) if found else "",
        "source": "installed-file",
        "bound_seconds": SHIM_DRIFT_BOUND_SECONDS,
        "reap_present": bool(found) and all(marker in found for marker in SHIM_REQUIRED_MARKERS),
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
            _write_text_atomic(SHIM_PATH, expected)
        except OSError as exc:
            verdict.update(
                state="failed",
                detail=(f"installed shim {verdict['found_sha'][:12] or 'missing'} != pin "
                        f"{verdict['expected_sha'][:12]} and it could not be rewritten: "
                        f"{type(exc).__name__}: {exc}"))
            return verdict
        verdict["repaired"].append("shim")
        found = _text_of(SHIM_PATH)
        verdict["found_sha"] = _sha256_text(found) if found else ""
        verdict["reap_present"] = bool(found) and all(
            marker in found for marker in SHIM_REQUIRED_MARKERS)
    if launcher and str(SHIM_PATH) not in _text_of(VBS_PATH):
        try:
            _write_text_atomic(VBS_PATH, launcher)
        except OSError as exc:
            verdict.update(
                state="failed",
                detail=(f"the task's launcher does not call {SHIM_PATH.name} and could not be "
                        f"rewritten: {type(exc).__name__}: {exc}"))
            return verdict
        verdict["repaired"].append("vbs")
    task_state, task_entry = _task_entry()
    verdict["task_state"] = task_state
    verdict["task_entry"] = task_entry
    if verdict["repaired"]:
        verdict["state"] = "repaired"
        verdict["detail"] = "repaired " + ", ".join(verdict["repaired"]) + f" from pin {str(sha)[:12]}"
    if verdict["found_sha"] != verdict["expected_sha"]:
        verdict.update(
            state="failed",
            detail=(f"installed shim {verdict['found_sha'][:12] or 'missing'} != pin "
                    f"{verdict['expected_sha'][:12]} after repair"))
        return verdict
    if not verdict["reap_present"]:
        verdict.update(
            state="failed",
            detail="the installed shim carries no reap (" + ", ".join(SHIM_REQUIRED_MARKERS) + ")")
        return verdict
    if task_state in ("missing", "error", "unreadable"):
        verdict.update(
            state="failed",
            detail=f"the scheduled task cannot be verified ({task_state}): {task_entry}")
        return verdict
    if task_state == "found":
        lowered = task_entry.lower()
        if "watch-hidden.vbs" not in lowered and "run-watch.py" not in lowered:
            verdict.update(
                state="failed",
                detail=f"the scheduled task runs something else: {task_entry}")
    return verdict


'''

s = s.replace(ANCHOR, BLOCK + ANCHOR)
if "\nimport hashlib\n" not in s:
    s = s.replace("import json\nimport os\n", "import hashlib\nimport json\nimport os\n", 1)
p.write_text(s, encoding="utf-8")
print("helpers inserted; hashlib import:", "\nimport hashlib\n" in s)
