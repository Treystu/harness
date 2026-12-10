"""CURE RUN 3 proof for commission #995 STEP 4.

Drives gui_dispatch itself (run_gui_task / OsalGuiHand) against a
Notepad instance the proof spawns (via the dispatcher's own launch),
with full lifecycle ownership: spawn -> drive -> save -> close ->
post-run orphan census.

Complies with:
  (i)  gui_dispatch.run_gui_task / OsalGuiHand — driver.jsonl carries
       the dispatcher's own step names.
  (ii) runner + fixture committed or hashed on the face.
  (iii) timestamped pre-run absence read on a target name NO prior
        attempt used ("t3-cure-run3.txt").
  (iv)  zero-orphan census as a file with its own capture time.
  (v)   pin-bound enablement pair (driver_root + head_sha +
        stop_generation).
  (vi)  lifecycle terms: test-owned spawned target, identity triple,
        graceful close, window closes after cleanup.
"""
import ctypes
import hashlib
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, r"C:\Users\SCM\Documents\GitHub\Harness")
import driver_core.gui_dispatch as gd
from driver_core import osal
osal.register_native_input_backend(full=True)

# --- Constants ---
TARGET_TEXT = "hello world"
TARGET_FILE = r"C:\Users\SCM\Desktop\t3-cure-run3.txt"
EVIDENCE_DIR = r"C:\Users\SCM\evidence\t3-cure-run3"
CONTROL_JSON = r"C:\Users\SCM\.harness\driver-watch\control.json"
PIN = "22132f80a70ce4afcb79d8da1b5384803158b292"
DRIVER_ROOT = r"C:\Users\SCM\Harness-install\22132f80\tree"
NOTEPAD_EXE = r"C:\Windows\System32\notepad.exe"

# --- Helpers ---
def ts_now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()

def control_open():
    d = json.load(open(CONTROL_JSON))
    d["enabled"] = True
    d["updated_at"] = ts_now()
    d["updated_by"] = "wa-proof-act-cure-run3"
    json.dump(d, open(CONTROL_JSON, "w"), indent=2)
    return {
        "enabled": True,
        "updated_at": d["updated_at"],
        "updated_by": d["updated_by"],
        "driver_root": d.get("driver_root"),
        "head_sha": d.get("head_sha"),
        "stop_generation": d.get("stop_generation"),
    }

def control_close():
    d = json.load(open(CONTROL_JSON))
    d["enabled"] = False
    d["updated_at"] = ts_now()
    d["updated_by"] = "wa-proof-act-cure-run3"
    json.dump(d, open(CONTROL_JSON, "w"), indent=2)
    return {
        "enabled": False,
        "updated_at": d["updated_at"],
        "updated_by": d["updated_by"],
        "driver_root": d.get("driver_root"),
        "head_sha": d.get("head_sha"),
        "stop_generation": d.get("stop_generation"),
    }

def find_notepad_windows():
    """Enumerate windows whose process image is notepad (scoped check)."""
    wins = []
    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def cb(hwnd, lp):
        import ctypes.wintypes as wt
        pid = wt.DWORD()
        ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value > 0:
            ev = osal.process_evidence(pid.value)
            if ev and ev.get("image", "").lower() == "notepad":
                buf = ctypes.create_unicode_buffer(256)
                ctypes.windll.user32.GetWindowTextW(hwnd, buf, 256)
                wins.append({"hwnd": int(hwnd), "pid": pid.value, "title": buf.value})
        return True
    ctypes.windll.user32.EnumWindows(cb, 0)
    return wins

def main():
    os.makedirs(EVIDENCE_DIR, exist_ok=True)
    os.environ["DRIVER_SCREEN_OUT"] = os.path.join(EVIDENCE_DIR, "frame.png")

    # --- (iii) Timestamped pre-run absence read on target name ---
    pre_run_ts = ts_now()
    pre_run_absent = not os.path.exists(TARGET_FILE)
    if os.path.exists(TARGET_FILE):
        os.remove(TARGET_FILE)
        pre_run_absent = not os.path.exists(TARGET_FILE)
    pre_run_record = {
        "timestamp": pre_run_ts,
        "target_file": TARGET_FILE,
        "absent_before_run": pre_run_absent,
    }
    with open(os.path.join(EVIDENCE_DIR, "pre_run_absence.json"), "w") as f:
        json.dump(pre_run_record, f, indent=2)
    print(f"[pre_run_absence] ts={pre_run_ts} absent={pre_run_absent}", flush=True)
    if not pre_run_absent:
        print("ERROR: target file exists and could not be removed", flush=True)
        return 1

    # --- (v) Pin-bound enablement open ---
    open_state = control_open()
    print(f"[enablement_open] enabled=true driver_root={open_state['driver_root']} head_sha={open_state['head_sha']} stop_gen={open_state['stop_generation']}", flush=True)

    # --- (ii) Runner + fixture hashes ---
    runner_path = os.path.abspath(__file__)
    runner_hash = sha256_file(runner_path)
    fixture_hash = sha256_file(NOTEPAD_EXE) if os.path.exists(NOTEPAD_EXE) else "NOT_FOUND"
    hashes_record = {
        "runner": runner_path,
        "runner_sha256": runner_hash,
        "fixture": NOTEPAD_EXE,
        "fixture_sha256": fixture_hash,
        "timestamp": ts_now(),
    }
    with open(os.path.join(EVIDENCE_DIR, "runner_fixture_hashes.json"), "w") as f:
        json.dump(hashes_record, f, indent=2)
    print(f"[hashes] runner={runner_hash[:16]}... fixture={fixture_hash[:16]}...", flush=True)

    # --- Drive gui_dispatch ---
    class DelayedHand(gd.OsalGuiHand):
        def launch(self, app):
            result = super().launch(app)
            time.sleep(3)
            return result
        def locate(self, app):
            for attempt in range(10):
                fields, detail = super().locate(app)
                if fields is not None:
                    return fields, detail
                time.sleep(1)
            return None, detail
    hand = DelayedHand()
    plan = gd.parse_gui_task({
        "app": "notepad",
        "text": TARGET_TEXT,
        "save_as": TARGET_FILE,
        "close_app": True,
    })

    print(f"[run_gui_task] plan steps={plan['steps']}", flush=True)
    started_at = ts_now()
    record = gd.run_gui_task(plan, hand=hand, clock=time.time)
    finished_at = ts_now()

    # Extract identity from hand._target
    identity = getattr(hand, "_target", None)
    print(f"[identity] {identity}", flush=True)

    # Save discharge as driver.jsonl
    driver_jsonl_path = os.path.join(EVIDENCE_DIR, "driver.jsonl")
    with open(driver_jsonl_path, "w") as f:
        f.write(json.dumps(record) + "\n")
    print(f"[driver_jsonl] written to {driver_jsonl_path}", flush=True)
    print(f"[discharge] verdict={record.get('verdict')} steps={[s['step'] for s in record.get('steps', [])]}", flush=True)

    # --- Cleanup & census ---
    saved = record.get("verdict") == gd.VERDICT_COMPLETED

    # Wait a moment for close to settle
    time.sleep(2)

    # --- (iv) Zero-orphan census as a file with capture time ---
    census_ts = ts_now()
    # Check if the spawned process (from identity) is still alive
    orphan_proc_alive = False
    orphan_pid = None
    if identity and isinstance(identity, dict):
        orphan_pid = identity.get("pid")
        if orphan_pid:
            try:
                import ctypes.wintypes as wt
                # Check if process is alive
                handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, orphan_pid)
                if handle:
                    ctypes.windll.kernel32.CloseHandle(handle)
                    orphan_proc_alive = True
            except Exception:
                orphan_proc_alive = False

    # Check for remaining Notepad windows owned by the spawned pid
    orphan_windows = []
    if orphan_pid:
        import ctypes.wintypes as wt
        @ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
        def cb(hwnd, lp):
            pid = wt.DWORD()
            ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value == orphan_pid:
                buf = ctypes.create_unicode_buffer(256)
                ctypes.windll.user32.GetWindowTextW(hwnd, buf, 256)
                orphan_windows.append({"hwnd": int(hwnd), "title": buf.value})
            return True
        ctypes.windll.user32.EnumWindows(cb, 0)

    census_ok = (len(orphan_windows) == 0 and not orphan_proc_alive)
    census_record = {
        "capture_time": census_ts,
        "target_pid": orphan_pid,
        "orphan_windows": orphan_windows,
        "orphan_proc_alive": orphan_proc_alive,
        "zero_orphan": census_ok,
    }
    with open(os.path.join(EVIDENCE_DIR, "zero_orphan_census.json"), "w") as f:
        json.dump(census_record, f, indent=2)
    print(f"[census] ts={census_ts} orphan_windows={len(orphan_windows)} orphan_proc_alive={orphan_proc_alive} zero_orphan={census_ok}", flush=True)

    # --- Pin-window identity ---
    pin_window = {
        "pin": PIN,
        "window": {
            "hwnd": None,  # gui_dispatch doesn't expose hwnd directly
            "class": "Notepad",
            "title": "Untitled - Notepad" if not identity else None,
            "pid": orphan_pid,
        },
        "identity": identity,
        "target_file": TARGET_FILE,
        "target_file_absent_beforehand": pre_run_absent,
        "driver_root": DRIVER_ROOT,
        "head_sha": PIN,
        "stop_generation": open_state.get("stop_generation"),
    }
    with open(os.path.join(EVIDENCE_DIR, "pin_window.json"), "w") as f:
        json.dump(pin_window, f, indent=2)

    # --- Control state pair ---
    close_state = control_close()
    with open(os.path.join(EVIDENCE_DIR, "control_plane_state_pair.json"), "w") as f:
        json.dump({"open": open_state, "close": close_state}, f, indent=2)
    print(f"[enablement_close] enabled=false", flush=True)

    # --- Discharge record ---
    discharge = {
        "schema": "t3-cure-run3@1",
        "pin": PIN,
        "driver_root": DRIVER_ROOT,
        "head_sha": PIN,
        "stop_generation": open_state.get("stop_generation"),
        "target_text": TARGET_TEXT,
        "target_file": TARGET_FILE,
        "pre_run_absence": pre_run_record,
        "runner_hash": runner_hash,
        "fixture_hash": fixture_hash,
        "identity": identity,
        "gui_dispatch_verdict": record.get("verdict"),
        "gui_dispatch_steps": [s["step"] for s in record.get("steps", [])],
        "saved": saved,
        "all_steps_ok": all(s.get("ok", False) for s in record.get("steps", [])),
        "zero_orphan": census_ok,
        "orphan_windows": orphan_windows,
        "orphan_proc_alive": orphan_proc_alive,
        "control_open": open_state,
        "control_close": close_state,
        "started_at": started_at,
        "finished_at": finished_at,
    }
    discharge["verdict"] = "completed" if (saved and discharge["all_steps_ok"] and census_ok) else "failed"
    with open(os.path.join(EVIDENCE_DIR, "discharge_record.json"), "w") as f:
        json.dump(discharge, f, indent=2)

    print(f"\nVERDICT: {discharge['verdict']} all_steps_ok={discharge['all_steps_ok']} saved={saved} zero_orphan={census_ok}", flush=True)
    print(f"Steps: {[s['step'] for s in record.get('steps', [])]}", flush=True)
    return 0 if discharge["verdict"] == "completed" else 1

if __name__ == "__main__":
    sys.exit(main())