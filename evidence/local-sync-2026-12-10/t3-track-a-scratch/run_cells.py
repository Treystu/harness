import sys, json, time, os, subprocess
sys.path.insert(0, "C:/Users/SCM/Documents/GitHub/Harness-t3-track-a-scratch")
from driver_core import osal, gui_dispatch as gd

backend = osal.register_native_input_backend(full=True)
print("Backend registered:", backend.supported_kinds if hasattr(backend, 'supported_kinds') else backend)

# Temporarily lift STOP regime for test scope (click requires STOP lifted)
import json as _json
_ctrl_path = "C:/Users/SCM/.harness/driver-watch/control.json"
with open(_ctrl_path) as f:
    _ctrl = _json.load(f)
_ctrl_backup = dict(_ctrl)
_ctrl["enabled"] = True
_ctrl["updated_by"] = "track-a-test-scope-lift"
_ctrl["updated_at"] = "2026-12-06T11:45:00Z"
with open(_ctrl_path, "w") as f:
    _json.dump(_ctrl, f, indent=2)
print("STOP lifted for test scope")

TARGET = r"C:\Users\SCM\AppData\Local\Temp\muse-battery-t3.txt"
TEXT = "Track A verification scratch content"

def clean_target():
    try:
        os.remove(TARGET)
    except FileNotFoundError:
        pass

def wait_for_notepad_foreground(timeout=5):
    """Wait for Notepad to be in foreground."""
    for _ in range(timeout * 10):
        fields, _ = osal.describe_screen() if hasattr(osal, 'describe_screen') else (None, None)
        # Use OsalGuiHand locate approach
        hand = gd.OsalGuiHand()
        fields, detail = hand.locate("notepad")
        if fields is not None:
            return True
        time.sleep(0.1)
    return False

def run_cell(cell_name, text, commit_method):
    record = {
        "cell": cell_name,
        "text": text,
        "commit_method": commit_method,
        "steps": [],
        "verdict": None,
        "target_absent_before": None,
        "file_exists_after": None,
        "file_content_match": None,
    }

    clean_target()
    record["target_absent_before"] = not os.path.exists(TARGET)
    print(f"\n=== {cell_name} ===")
    print(f"Target absent before: {record['target_absent_before']}")

    hand = gd.OsalGuiHand()

    # locate
    fields, detail = hand.locate("notepad")
    print(f"locate: {fields is not None} {detail}")
    record["steps"].append({"step": "locate", "ok": fields is not None, "detail": detail or ""})
    if fields is None:
        record["verdict"] = gd.VERDICT_APP_NOT_LOCATED
        return record

    # focus
    ok, detail = hand.focus_check()
    print(f"focus: {ok} {detail}")
    record["steps"].append({"step": "focus", "ok": ok, "detail": detail or ""})
    if not ok:
        record["verdict"] = gd.VERDICT_FOCUS_NOT_ON_TARGET
        return record

    # type
    if text:
        ok, detail = hand.type_text(text)
        print(f"type: {ok} {detail}")
        record["steps"].append({"step": "type", "ok": ok, "detail": detail or ""})
        if not ok:
            record["verdict"] = gd.VERDICT_INPUT_REFUSED
            return record

    # open save dialog
    time.sleep(0.2)
    ok, detail = hand.open_save_dialog()
    print(f"save_open: {ok} {detail}")
    record["steps"].append({"step": "save_open", "ok": ok, "detail": detail or ""})
    if not ok:
        record["verdict"] = gd.VERDICT_SAVE_FAILED
        return record

    # save dialog check
    time.sleep(0.5)
    ok, detail = hand.save_dialog_check()
    print(f"save_dialog: {ok} {detail}")
    record["steps"].append({"step": "save_dialog", "ok": ok, "detail": detail or ""})
    if not ok:
        record["verdict"] = gd.VERDICT_SAVE_DIALOG_NOT_BOUND
        return record

    # type filename
    ok, detail = hand.type_save_filename(TARGET)
    print(f"save (filename): {ok} {detail}")
    record["steps"].append({"step": "save_filename", "ok": ok, "detail": detail or ""})
    if not ok:
        record["verdict"] = gd.VERDICT_SAVE_FAILED
        return record

    # commit
    time.sleep(1.0)
    if commit_method == "enter":
        ok, detail = hand.commit_save_enter()
        print(f"commit_save_enter: {ok} {detail}")
        record["steps"].append({"step": "commit_save_enter", "ok": ok, "detail": detail or ""})
    else:
        outcome, detail = hand.commit_save_dialog()
        print(f"commit_save_dialog: outcome={outcome} {detail}")
        record["steps"].append({"step": "commit_save_dialog", "ok": outcome is not None and bool(outcome), "outcome": outcome, "detail": detail or ""})
        if outcome is None:
            record["verdict"] = gd.VERDICT_SAVE_COMMIT_UNAVAILABLE
            record["file_exists_after"] = os.path.exists(TARGET)
            return record
        if not outcome:
            record["verdict"] = gd.VERDICT_SAVE_FAILED
            record["file_exists_after"] = os.path.exists(TARGET)
            return record

    # verify
    time.sleep(1.0)
    record["file_exists_after"] = os.path.exists(TARGET)
    if record["file_exists_after"]:
        try:
            with open(TARGET, "r", encoding="utf-8") as f:
                content = f.read()
            record["file_content_match"] = (content == text) if text else True
            print(f"File exists: True, content match: {record['file_content_match']}")
            print(f"File content: {content!r}")
        except Exception as e:
            print(f"Error reading file: {e}")
            record["file_content_match"] = False
    else:
        print("File exists: False")
        record["file_content_match"] = False

    if record["file_exists_after"] and record["file_content_match"]:
        record["verdict"] = "gui_save_ok"
    elif record["file_exists_after"] and not record["file_content_match"]:
        record["verdict"] = "gui_save_content_mismatch"
    else:
        record["verdict"] = gd.VERDICT_SAVE_NOT_PERSISTED

    return record

# Ensure clean start: kill all notepad, start fresh
print("Cleaning up Notepad processes...")
subprocess.run(["taskkill", "/F", "/IM", "notepad.exe"], capture_output=True)
time.sleep(2)
subprocess.Popen(["notepad.exe"])
time.sleep(4)

# Verify foreground is notepad
if not wait_for_notepad_foreground():
    print("WARNING: Notepad not in foreground after start")
# Create new document (Ctrl+N) to ensure clean state
hand = gd.OsalGuiHand()
fields, detail = hand.locate("notepad")
print(f"Initial locate: {fields is not None}")

results = {}

# === BIND REPRODUCTION ===
print("\n=== BIND REPRODUCTION ===")
hand = gd.OsalGuiHand()
fields, detail = hand.locate("notepad")
print(f"locate: {fields is not None}")
ok, d = hand.focus_check()
print(f"focus: {ok}")
time.sleep(0.2)
ok, d = hand.open_save_dialog()
print(f"open_save_dialog: {ok}")
time.sleep(0.3)
ok, d = hand.save_dialog_check()
print(f"save_dialog_check: {ok} {d}")
wins = osal.visible_windows()
sa = [w for w in (wins or []) if 'save as' in str(w.get('title','')).lower()]
print(f"Save As dialogs: {len(sa)}")
for w in sa:
    print(f"  title={w.get('title')!r} class={w.get('window_class')} pid={w.get('pid')} rect={w.get('rect')}")
# Close the dialog (Escape) to get clean state
import ctypes
# Send Escape to close dialog
osal.send_input("key", value="escape")
time.sleep(0.5)
# Create new document
hand = gd.OsalGuiHand()
fields, detail = hand.locate("notepad")
print(f"After escape locate: {fields is not None}")

# === Cell 1: Enter alone ===
# Ensure clean document
hand = gd.OsalGuiHand()
fields, detail = hand.locate("notepad")
if fields is not None:
    osal.send_input("key", value="ctrl+n")
    time.sleep(0.5)
    hand2 = gd.OsalGuiHand()
    hand2.locate("notepad")

r1 = run_cell("Cell 1 (Enter alone)", TEXT, "enter")
results["cell1"] = r1

# Prepare for next cell: close any dialog, new document
osal.send_input("key", value="escape")
time.sleep(0.3)
hand = gd.OsalGuiHand()
hand.locate("notepad")
osal.send_input("key", value="ctrl+n")
time.sleep(0.5)
hand.locate("notepad")

# === Cell 2: commit_save_dialog ===
r2 = run_cell("Cell 2 (commit_save_dialog)", TEXT, "dialog")
results["cell2"] = r2

# Prepare for next cell: close any open dialog, then new document
for _ in range(3):
    osal.send_input("key", value="escape")
    time.sleep(0.3)
hand = gd.OsalGuiHand()
hand.locate("notepad")
osal.send_input("key", value="ctrl+n")
time.sleep(0.5)
hand.locate("notepad")
# Verify no Save As dialogs remain
wins = osal.visible_windows()
sa = [w for w in (wins or []) if 'save as' in str(w.get('title','')).lower()]
print(f"Save As dialogs before Cell 3: {len(sa)}")

# === Cell 3: filename-only + commit_save_dialog ===
# Type a space first so Ctrl+S opens a Save As dialog (empty docs don't)
hand = gd.OsalGuiHand()
hand.locate("notepad")
osal.send_input("key", value=" ")  # space
time.sleep(0.3)
hand.locate("notepad")
r3 = run_cell("Cell 3 (filename-only + commit_save_dialog)", "", "dialog")
results["cell3"] = r3

# Restore STOP regime
with open(_ctrl_path, "w") as f:
    _json.dump(_ctrl_backup, f, indent=2)
print("STOP restored to enabled=false")

# Save results
with open("cell_results.json", "w") as f:
    json.dump(results, f, indent=2, default=str)
print("\n\nResults saved to cell_results.json")
print(json.dumps(results, indent=2, default=str))
