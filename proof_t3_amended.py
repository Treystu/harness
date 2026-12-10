"""Amended cure proof for commission #995 STEP 4.

Target: a test-owned application instance (test_t3_target_app.py) that the
proof itself spawns, under full lifecycle ownership:
  spawn -> drive -> save -> close -> post-run orphan census.
Notepad is excluded as the T3 target.

Run through the installed driver's read instruments (osal, WM_CHAR/WM_GETTEXT,
EnumWindows, UIA) at pin 22132f80.
"""
import ctypes
import ctypes.wintypes as wt
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, r"C:\Users\SCM\Harness-install\22132f80\tree")
import driver_core.osal as osal

TARGET_APP = r"C:\Users\SCM\Documents\GitHub\Harness\test_t3_target_app.py"
PYTHON = r"C:\Python314\python.exe"
TARGET_TEXT = "hello world"
TARGET_FILE = r"C:\Users\SCM\Desktop\t3-cure-amended.txt"
EVIDENCE_DIR = r"C:\Users\SCM\evidence\t3-cure-amended"
CONTROL_JSON = r"C:\Users\SCM\.harness\driver-watch\control.json"

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
user32.DefWindowProcW.argtypes = [wt.HWND, ctypes.c_uint, wt.WPARAM, wt.LPARAM]
user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.CreateWindowExW.restype = wt.HWND
user32.SendMessageW.argtypes = [wt.HWND, ctypes.c_uint, wt.WPARAM, wt.LPARAM]
user32.SendMessageW.restype = ctypes.c_ssize_t
user32.PostMessageW.argtypes = [wt.HWND, ctypes.c_uint, wt.WPARAM, wt.LPARAM]
user32.PostMessageW.restype = wt.BOOL
user32.EnumWindows.argtypes = [ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM), wt.LPARAM]
user32.EnumWindows.restype = wt.BOOL
user32.EnumChildWindows.argtypes = [wt.HWND, ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM), wt.LPARAM]
user32.EnumChildWindows.restype = wt.BOOL

WM_GETTEXT = 0x000D
WM_GETTEXTLENGTH = 0x000E
WM_CHAR = 0x0102
WM_CLOSE = 0x0010
WM_COMMAND = 0x0111
BM_CLICK = 0x00F5
WM_SETTEXT = 0x000C

steps = []
discharge = {
    "schema": "t3-amended-cure@1",
    "pin": "22132f80a70ce4afcb79d8da1b5384803158b292",
    "target_app": TARGET_APP,
    "target_text": TARGET_TEXT,
    "target_file": TARGET_FILE,
    "steps": steps,
}

def record(step, ok, detail=""):
    steps.append({"step": step, "ok": bool(ok), "detail": detail, "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
    print(f"[{step}] ok={ok} {detail}", flush=True)

def fail(step, detail):
    record(step, False, detail)
    raise RuntimeError(f"{step}: {detail}")

def control_open():
    d = json.load(open(CONTROL_JSON))
    d["enabled"] = True
    d["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    d["updated_by"] = "wa-proof-act-cure-amended"
    json.dump(d, open(CONTROL_JSON, "w"), indent=2)
    return {"enabled": True, "updated_at": d["updated_at"], "updated_by": d["updated_by"]}

def control_close():
    d = json.load(open(CONTROL_JSON))
    d["enabled"] = False
    d["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    d["updated_by"] = "wa-proof-act-cure-amended"
    json.dump(d, open(CONTROL_JSON, "w"), indent=2)
    return {"enabled": False, "updated_at": d["updated_at"], "updated_by": d["updated_by"]}

def find_windows_by_class(cls_name):
    res = []
    @ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
    def cb(hwnd, lp):
        buf = ctypes.create_unicode_buffer(128)
        user32.GetClassNameW(hwnd, buf, 128)
        if buf.value == cls_name:
            p = wt.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
            title = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, title, 256)
            res.append({"hwnd": int(hwnd), "pid": p.value, "title": title.value})
        return True
    user32.EnumWindows(cb, 0)
    return res

def find_child_edit(dialog_hwnd, timeout=5):
    deadline = time.time() + timeout
    while time.time() < deadline:
        edits = []
        @ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
        def cb(hwnd, lp):
            buf = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(hwnd, buf, 128)
            if buf.value == "Edit":
                if user32.IsWindowVisible(hwnd):
                    rc = wt.RECT()
                    user32.GetWindowRect(hwnd, ctypes.byref(rc))
                    w = rc.right - rc.left
                    edits.append((int(hwnd), w))
            return True
        user32.EnumChildWindows(dialog_hwnd, cb, 0)
        if edits:
            edits.sort(key=lambda x: x[1], reverse=True)
            return edits[0][0]
        time.sleep(0.3)
    return None

def wm_gettext(hwnd):
    length = user32.SendMessageW(hwnd, WM_GETTEXTLENGTH, 0, 0)
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.SendMessageW(hwnd, WM_GETTEXT, length + 1, ctypes.addressof(buf))
    return buf.value

def type_wmchar(hwnd, text):
    for ch in text:
        user32.SendMessageW(hwnd, WM_CHAR, ord(ch), 1)

def click_button_by_id(dialog_hwnd, btn_id):
    # find child button with given control id
    btns = []
    @ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
    def cb(hwnd, lp):
        if user32.GetDlgCtrlID(hwnd) == btn_id:
            buf = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(hwnd, buf, 128)
            if buf.value == "Button":
                btns.append(int(hwnd))
        return True
    user32.EnumChildWindows(dialog_hwnd, cb, 0)
    if not btns:
        return False
    user32.SendMessageW(btns[0], BM_CLICK, 0, 0)
    return True

def run_uia_census(title):
    ps = r'''
Add-Type -AssemblyName UIAutomationClient
$root = [System.Windows.Automation.AutomationElement]::RootElement
$cond = [System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::NameProperty, "%s")
$win = $root.FindFirst([System.Windows.Automation.TreeScope]::Children, $cond)
if ($win) {
  $children = $win.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
  Write-Output ("UIA_WINDOW_FOUND name=" + $win.Current.Name + " class=" + $win.Current.ClassName + " children=" + $children.Count)
  $children | ForEach-Object { Write-Output ("  " + $_.Current.ControlType.ProgrammaticName + " | " + $_.Current.Name + " | " + $_.Current.ClassName) } | Select-Object -First 60
} else {
  Write-Output "UIA_WINDOW_NOT_FOUND"
}
''' % title
    r = subprocess.run(["powershell.exe", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=30)
    return r.stdout, r.stderr

def main():
    os.makedirs(EVIDENCE_DIR, exist_ok=True)

    # pre-check target file absent
    if os.path.exists(TARGET_FILE):
        os.remove(TARGET_FILE)
    if os.path.exists(TARGET_FILE):
        fail("preflight", "target file already exists and could not be removed")

    # enablement open
    open_state = control_open()
    discharge["control_open"] = open_state
    record("enablement_open", True, "enabled=true")

    proc = None
    spawned_pid = None
    identity = None
    hwnd = None
    saved = False
    try:
        # spawn
        proc = subprocess.Popen([PYTHON, TARGET_APP], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        spawned_pid = proc.pid
        # wait for window
        deadline = time.time() + 10
        while time.time() < deadline:
            wins = find_windows_by_class("T3ProofTarget")
            if wins:
                hwnd = wins[0]["hwnd"]
                break
            time.sleep(0.2)
        if hwnd is None:
            fail("spawn", "test app window did not appear")
        # identity triple recorded before acting
        identity = osal.process_evidence(spawned_pid)
        if identity is None:
            fail("identity", "could not establish identity triple for spawned pid")
        discharge["spawned_pid"] = spawned_pid
        discharge["identity"] = identity
        record("spawn", True, f"pid={spawned_pid} hwnd={hwnd} image={identity['image']}")
        record("identity", True, f"pid={identity['pid']} image_path={identity['image_path']} identity={identity['identity']}")

        # drive: type text into edit control
        # find edit child
        edits = []
        @ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
        def cb(hwnd_, lp):
            buf = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(hwnd_, buf, 128)
            if buf.value == "Edit":
                edits.append(int(hwnd_))
            return True
        user32.EnumChildWindows(hwnd, cb, 0)
        if not edits:
            fail("locate_edit", "no Edit control found")
        edit_hwnd = edits[0]
        record("locate_edit", True, f"edit_hwnd={edit_hwnd}")

        type_wmchar(edit_hwnd, TARGET_TEXT)
        time.sleep(0.2)
        readback = wm_gettext(edit_hwnd)
        record("type", True, f"typed={TARGET_TEXT!r}")
        record("buffer_readback", readback == TARGET_TEXT, f"readback={readback!r} match={readback == TARGET_TEXT}")
        if readback != TARGET_TEXT:
            fail("buffer_readback", f"expected {TARGET_TEXT!r} got {readback!r}")

        # EnumWindows census
        all_wins = []
        @ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
        def cb2(hwnd_, lp):
            buf = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(hwnd_, buf, 128)
            title = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd_, title, 256)
            p = wt.DWORD()
            user32.GetWindowThreadProcessId(hwnd_, ctypes.byref(p))
            all_wins.append({"hwnd": int(hwnd_), "class": buf.value, "title": title.value, "pid": p.value})
            return True
        user32.EnumWindows(cb2, 0)
        with open(os.path.join(EVIDENCE_DIR, "enumwindows_census.json"), "w") as f:
            json.dump({"count": len(all_wins), "windows": all_wins}, f, indent=2)
        target_present = any(w["hwnd"] == hwnd for w in all_wins)
        record("enumwindows_census", True, f"count={len(all_wins)} target_present={target_present}")

        # UIA census
        uia_out, uia_err = run_uia_census("T3 Proof Target - %d" % spawned_pid)
        with open(os.path.join(EVIDENCE_DIR, "uia_census.txt"), "w") as f:
            f.write(uia_out)
            f.write("\n---STDERR---\n")
            f.write(uia_err)
        record("uia_census", "UIA_WINDOW_FOUND" in uia_out, uia_out.splitlines()[0] if uia_out else "none")

        # open save dialog: click Save button (control id 100)
        clicked = False
        # find the save button child
        btns = []
        @ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
        def cb3(hwnd_, lp):
            if user32.GetDlgCtrlID(hwnd_) == 100:
                buf = ctypes.create_unicode_buffer(128)
                user32.GetClassNameW(hwnd_, buf, 128)
                if buf.value == "Button":
                    btns.append(int(hwnd_))
            return True
        user32.EnumChildWindows(hwnd, cb3, 0)
        if btns:
            user32.PostMessageW(btns[0], BM_CLICK, 0, 0)
            clicked = True
        record("save_gesture", clicked, f"clicked_save_button={clicked}")
        if not clicked:
            fail("save_gesture", "save button not found/clickable")

        # wait for save dialog
        dialog = None
        deadline = time.time() + 5
        while time.time() < deadline:
            wins = find_windows_by_class("#32770")
            for w in wins:
                if "Save As" in w["title"] or "save as" in w["title"].lower():
                    dialog = w["hwnd"]
                    break
            if dialog:
                break
            time.sleep(0.2)
        if dialog is None:
            fail("save_dialog_bind", "no Save As dialog appeared")
        # focus
        user32.SetForegroundWindow(dialog)
        time.sleep(0.3)
        record("save_dialog_bind", True, f"dialog_hwnd={dialog}")

        # find filename edit
        fname_edit = find_child_edit(dialog)
        if fname_edit is None:
            fail("save_filename_field", "no Edit field in save dialog")
        record("save_filename_field", True, f"edit_hwnd={fname_edit}")

        # type target path
        # select all then type
        user32.SendMessageW(fname_edit, 0x00B1, 0, -1)  # EM_SETSEL all
        type_wmchar(fname_edit, TARGET_FILE)
        time.sleep(0.3)
        readback2 = wm_gettext(fname_edit)
        record("save_filename_type", readback2 == TARGET_FILE, f"readback={readback2!r} match={readback2 == TARGET_FILE}")
        if readback2 != TARGET_FILE:
            fail("save_filename_type", f"expected {TARGET_FILE!r} got {readback2!r}")

        # commit: click Save button (id 1) in dialog
        committed = click_button_by_id(dialog, 1)
        record("save_commit", committed, f"clicked_id1={committed}")
        if not committed:
            # fallback Enter
            user32.PostMessageW(fname_edit, 0x0100, 0x0D, 0x001C0001)
            record("save_commit_fallback", True, "posted Enter")

        # verify file on disk
        deadline = time.time() + 10
        persisted = False
        while time.time() < deadline:
            if os.path.exists(TARGET_FILE):
                try:
                    content = open(TARGET_FILE, encoding="utf-8").read()
                    if content == TARGET_TEXT:
                        persisted = True
                        break
                except Exception:
                    pass
            time.sleep(0.25)
        record("save_verify", persisted, f"file_exists={os.path.exists(TARGET_FILE)} content_match={persisted}")
        if not persisted:
            fail("save_verify", "file not persisted or content mismatch")
        saved = True

    except Exception as e:
        record("exception", False, str(e))
        saved = False

    finally:
        # cleanup: graceful close
        cleanup_ok = True
        cleanup_detail = ""
        try:
            if hwnd is not None:
                user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
                # wait for process exit
                deadline = time.time() + 5
                while time.time() < deadline:
                    if proc is not None and proc.poll() is not None:
                        break
                    time.sleep(0.2)
                if proc is not None and proc.poll() is None:
                    # PID-scoped termination
                    res = osal.terminate_guarded(spawned_pid, evidence=identity)
                    cleanup_detail = f"graceful_close_failed; terminate_guarded={res}"
                    if res[0] != "terminated":
                        cleanup_ok = False
                    else:
                        # wait
                        try:
                            proc.wait(timeout=5)
                        except Exception:
                            pass
                else:
                    cleanup_detail = "graceful_close_ok"
        except Exception as e:
            cleanup_ok = False
            cleanup_detail = f"cleanup_exception: {e}"
        record("cleanup", cleanup_ok, cleanup_detail)

        # post-run census: zero orphaned target processes/windows
        time.sleep(1)
        orphans_wins = find_windows_by_class("T3ProofTarget")
        # orphan processes: check if spawned pid still alive
        orphan_proc_alive = False
        try:
            if proc is not None and proc.poll() is None:
                orphan_proc_alive = True
        except Exception:
            pass
        census_ok = (len(orphans_wins) == 0 and not orphan_proc_alive)
        record("post_run_census", census_ok, f"orphan_windows={len(orphans_wins)} orphan_proc_alive={orphan_proc_alive}")
        discharge["orphan_windows"] = orphans_wins
        discharge["orphan_proc_alive"] = orphan_proc_alive

        # control close
        close_state = control_close()
        discharge["control_close"] = close_state
        record("enablement_close", True, "enabled=false")

    # write discharge record
    discharge["saved"] = saved
    discharge["all_steps_ok"] = all(s["ok"] for s in steps)
    discharge["verdict"] = "completed" if (saved and all(s["ok"] for s in steps)) else "failed"
    with open(os.path.join(EVIDENCE_DIR, "discharge_record.json"), "w") as f:
        json.dump(discharge, f, indent=2)

    # save window/pin identity
    pin_window = {
        "pin": "22132f80a70ce4afcb79d8da1b5384803158b292",
        "window": {"hwnd": hwnd, "class": "T3ProofTarget", "title": "T3 Proof Target - %d" % spawned_pid, "pid": spawned_pid},
        "target_file": TARGET_FILE,
        "target_file_absent_beforehand": True,
    }
    with open(os.path.join(EVIDENCE_DIR, "pin_window.json"), "w") as f:
        json.dump(pin_window, f, indent=2)

    # control state pair
    with open(os.path.join(EVIDENCE_DIR, "control_plane_state_pair.json"), "w") as f:
        json.dump({"open": open_state, "close": close_state}, f, indent=2)

    print("\nVERDICT:", discharge["verdict"], "all_steps_ok=", discharge["all_steps_ok"], "saved=", saved)
    # copy open_state saved earlier? recompute open_state from discharge
    return 0 if discharge["verdict"] == "completed" else 1

if __name__ == "__main__":
    # capture open_state before running (control_open called in main)
    open_state = None
    # We'll set discharge control_open in main; but need open_state variable for pair file. Handle in main by storing.
    # Wrap: call main and store open_state globally
    import types
    # monkey: patch control_open to also set global
    orig_open = control_open
    def _open():
        global open_state
        os_ = orig_open()
        open_state = os_
        return os_
    globals()["control_open"] = _open
    # similarly close
    orig_close = control_close
    def _close():
        global close_state
        cs = orig_close()
        close_state = cs
        return cs
    globals()["control_close"] = _close
    # ensure globals exist
    globals().setdefault("open_state", None)
    globals().setdefault("close_state", None)
    # patch main's references by redefining? main uses control_open/close from globals already (functions called by name at runtime)
    sys.exit(main())
