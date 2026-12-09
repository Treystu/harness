"""STEP-4 RUN 4 runner — commission #995, T3 cell proof.

Target: test-owned T3ProofTarget application (test_t3_target_app.py),
NOT Notepad. Driven through gui_dispatch.run_gui_task with a hand that
launches the test-owned fixture.

Requirements (commission #995 STEP-4 RUN 4):
- Absence READ never produced: pre-run absence is a READ check only;
  no file is created or deleted to establish absence.
- No deletion of any measured path anywhere in the run text or launch line.
- One frame per checkpoint under distinct paths.
- Runner + fixture committed to DUV repo before execution.
- Full pin-bound enablement pair, both censuses, timed zero-orphan census,
  cleanup leg first-class.

NO machine act is taken by this script's authoring. Execution is authorized
only by Verification's source-audit PASS and the gate's GO line.
"""
import base64
import ctypes
import ctypes.wintypes as wt
import hashlib
import json
import os
import subprocess
import sys
import time

# Pinned harness tree on path for driver_core (NOT the mutable checkout)
PINNED_HARNESS_ROOT = r"C:\Users\SCM\Harness-install\22132f80\tree"
HARNESS_ROOT = PINNED_HARNESS_ROOT
sys.path.insert(0, HARNESS_ROOT)

# F-A global state for absence-recheck emission (shared with wrapper).
_ABSENCE_STATE = {"record": None, "emitted": False}

from driver_core import gui_dispatch as gd
from driver_core import osal

# Register this proof's test-owned application in the dispatch allowlist.
# The harness's code-owned allowlist (pinned tree, unchanged) declares only
# notepad/freebuff; run_gui_task refuses any app not listed before the hand
# is called, so the proof's own app must be registered here, in the runner,
# without widening the pinned harness. locate() is overridden below.
gd.APP_ALLOWLIST["t3proof"] = {"windows": "T3ProofTarget"}

# Register native input backend for type support (full=True for type kind)
osal.register_native_input_backend(full=True)

# Paths
DUV_ROOT = r"C:\Users\SCM\Desktop\DUV-clone"
FIXTURE_PATH = os.path.join(DUV_ROOT, "test_t3_target_app.py")
PYTHON = r"C:\Python314\python.exe"
TARGET_TEXT = "hello world"
TARGET_FILE = r"C:\Users\SCM\Desktop\t3-run9.txt"
EVIDENCE_DIR = r"C:\Users\SCM\evidence\t3-run9"
CONTROL_JSON = r"C:\Users\SCM\.harness\driver-watch\control.json"
PIN = "22132f80a70ce4afcb79d8da1b5384803158b292"

# F-A: binding is provided by the committed audit_attestation.json (loaded in
# main()), not by in-file constants, which cannot self-reference their own hash.

user32 = ctypes.windll.user32

# --- Control plane helpers ---
def control_open():
    d = json.load(open(CONTROL_JSON))
    # (4) control fields checked for presence AND equality to measured
    # root/head before enable; .get with unchecked values is refused.
    root = d.get("driver_root")
    head = d.get("head_sha")
    sg = d.get("stop_generation")
    paused = d.get("paused")
    if root is None or head is None or sg is None or paused is None:
        raise ValueError("control fields missing: root=%r head=%r stop_generation=%r paused=%r"
                         % (root, head, sg, paused))
    if os.path.normpath(str(root)).casefold() != os.path.normpath(PINNED_HARNESS_ROOT).casefold():
        raise ValueError("control root mismatch: %r != %r" % (root, PINNED_HARNESS_ROOT))
    if str(head) != PIN:
        raise ValueError("control head mismatch: %r != %r" % (head, PIN))
    if paused is not False:
        raise ValueError("control plane is paused")
    d["enabled"] = True
    d["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    d["updated_by"] = "wa-proof-act-run4"
    json.dump(d, open(CONTROL_JSON, "w"), indent=2)
    return {"enabled": True, "updated_at": d["updated_at"], "updated_by": d["updated_by"],
            "root": root, "head": head,
            "stop_generation": sg, "paused": paused}

def control_close():
    d = json.load(open(CONTROL_JSON))
    root = d.get("driver_root")
    head = d.get("head_sha")
    sg = d.get("stop_generation")
    paused = d.get("paused")
    if root is None or head is None or sg is None:
        raise ValueError("control fields missing on close: root=%r head=%r sg=%r" % (root, head, sg))
    if os.path.normpath(str(root)).casefold() != os.path.normpath(PINNED_HARNESS_ROOT).casefold():
        raise ValueError("control root mismatch on close: %r" % root)
    if str(head) != PIN:
        raise ValueError("control head mismatch on close: %r" % head)
    d["enabled"] = False
    d["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    d["updated_by"] = "wa-proof-act-run4"
    json.dump(d, open(CONTROL_JSON, "w"), indent=2)
    return {"enabled": False, "updated_at": d["updated_at"], "updated_by": d["updated_by"],
            "root": root, "head": head,
            "stop_generation": sg, "paused": paused}

def _verify_harness_pin():
    try:
        out = subprocess.check_output(["git", "-C", HARNESS_ROOT, "rev-parse", "HEAD"],
                                     text=True, stderr=subprocess.STDOUT).strip()
    except Exception as e:
        return False, str(e)
    return out == PIN, out

def _started_filetime(started_at_unix):
    # Convert unix epoch seconds to Windows FILETIME (100ns since 1601).
    try:
        return int((float(started_at_unix) + 11644473600.0) * 10000000.0)
    except (TypeError, ValueError):
        return 0

def _parent_pid(pid):
    # Windows parent pid via Toolhelp32Snapshot; None if unreadable.
    try:
        import ctypes
        from ctypes import wintypes
        TH32CS_SNAPPROCESS = 0x00000002
        class PROCESSENTRY32(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                        ("th32ProcessID", wintypes.DWORD),
                        ("th32DefaultHeapID", ctypes.c_size_t),
                        ("th32ModuleID", wintypes.DWORD),
                        ("cntThreads", wintypes.DWORD),
                        ("th32ParentProcessID", wintypes.DWORD),
                        ("pcPriClassBase", ctypes.c_long),
                        ("dwFlags", wintypes.DWORD),
                        ("szExeFile", ctypes.c_char * 260)]
        snap = ctypes.windll.kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if snap in (0, -1, None):
            return None
        entry = PROCESSENTRY32()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32)
        ok = ctypes.windll.kernel32.Process32First(snap, ctypes.byref(entry))
        while ok:
            if entry.th32ProcessID == int(pid):
                ppid = entry.th32ParentProcessID
                ctypes.windll.kernel32.CloseHandle(snap)
                return int(ppid) if ppid else None
            ok = ctypes.windll.kernel32.Process32Next(snap, ctypes.byref(entry))
        ctypes.windll.kernel32.CloseHandle(snap)
        return None
    except Exception:
        return None

def _enumerate_fixture_processes():
    # T2: enumerate every process of the target image (fixture process set).
    # Returns list of dicts with pid, image, image_path, command_line,
    # identity, window_count. Notepad is excluded by construction.
    result = []
    try:
        import ctypes
        from ctypes import wintypes
        psapi = ctypes.windll.psapi
        pids = (wintypes.DWORD * 4096)()
        cb = ctypes.sizeof(pids)
        needed = wintypes.DWORD()
        if not psapi.EnumProcesses(ctypes.byref(pids), cb, ctypes.byref(needed)):
            return result
        n = needed.value // ctypes.sizeof(wintypes.DWORD)
        all_pids = [pids[i] for i in range(n) if pids[i]]
    except Exception:
        return result
    # window owners for T3ProofTarget
    try:
        wins = find_windows_by_class("T3ProofTarget")
    except Exception:
        wins = []
    window_counts = {}
    for w in wins:
        window_counts[w["pid"]] = window_counts.get(w["pid"], 0) + 1
    for pid in all_pids:
        ev = osal.process_evidence(pid)
        if ev is None:
            continue
        cl = ev.get("command_line", "") or ""
        is_fixture = ("test_t3_target_app.py" in cl)
        if (not is_fixture) and (pid not in window_counts):
            continue
        result.append({
            "pid": pid,
            "image": ev.get("image"),
            "image_path": ev.get("image_path"),
            "command_line": cl,
            "identity": ev.get("identity"),
            "window_count": window_counts.get(pid, 0),
        })
    return result

def _enumerate_all_processes():
    # Returns dict pid->ppid for all processes via Toolhelp32.
    result = {}
    try:
        import ctypes
        from ctypes import wintypes
        TH32CS_SNAPPROCESS = 0x00000002
        class PROCESSENTRY32(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                        ("th32ProcessID", wintypes.DWORD),
                        ("th32DefaultHeapID", ctypes.c_size_t),
                        ("th32ModuleID", wintypes.DWORD),
                        ("cntThreads", wintypes.DWORD),
                        ("th32ParentProcessID", wintypes.DWORD),
                        ("pcPriClassBase", ctypes.c_long),
                        ("dwFlags", wintypes.DWORD),
                        ("szExeFile", ctypes.c_char * 260)]
        snap = ctypes.windll.kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if snap in (0, -1, None):
            return result
        entry = PROCESSENTRY32()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32)
        ok = ctypes.windll.kernel32.Process32First(snap, ctypes.byref(entry))
        while ok:
            result[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
            ok = ctypes.windll.kernel32.Process32Next(snap, ctypes.byref(entry))
        ctypes.windll.kernel32.CloseHandle(snap)
    except Exception:
        pass
    return result


def _enumerate_descendants(root_pid):
    # (3b) Enumerate all descendant PIDs of root_pid via process tree.
    ppid_map = _enumerate_all_processes()
    # build children map
    children = {}
    for pid, ppid in ppid_map.items():
        children.setdefault(ppid, []).append(pid)
    # BFS/DFS from root_pid
    result = []
    stack = [root_pid]
    seen = {root_pid}
    while stack:
        cur = stack.pop()
        for c in children.get(cur, []):
            if c not in seen:
                seen.add(c)
                result.append(c)
                stack.append(c)
    return result


def _guid_from_str(s):
    # Parse a GUID string into a GUID struct.
    import ctypes
    class GUID(ctypes.Structure):
        _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort),
                    ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_byte * 8)]
    g = GUID()
    # remove braces
    s = s.strip().strip("{}")
    parts = s.split("-")
    g.Data1 = int(parts[0], 16)
    g.Data2 = int(parts[1], 16)
    g.Data3 = int(parts[2], 16)
    d4 = parts[3] + parts[4]
    for i in range(8):
        g.Data4[i] = int(d4[i*2:(i+1)*2], 16)
    return g


def _uia_top_level_census():
    """(3a) Independent same-run UIA census: enumerate top-level windows
    and their PIDs via the uiautomation package (IUIAutomation),
    independent of EnumWindows/Toolhelp32."""
    result = []
    try:
        import uiautomation as auto
        # Get root element and enumerate top-level windows via UIA
        root = auto.GetRootControl()
        # Enumerate children (top-level windows) via UIA
        children = root.GetChildren()
        for c in children:
            try:
                pid = c.ProcessId
                name = c.Name
                result.append({"pid": int(pid), "name": name, "source": "uia"})
            except Exception:
                continue
        # Also walk descendants one level for richer census
        try:
            for c in root.GetDescendants(depth=1, timeout=2):
                try:
                    pid = c.ProcessId
                    name = c.Name
                    if not any(r.get("pid") == pid and r.get("name") == name for r in result):
                        result.append({"pid": int(pid), "name": name, "source": "uia"})
                except Exception:
                    continue
        except Exception:
            pass
    except Exception as e:
        result.append({"error": str(e), "source": "uia"})
    return result
    # (legacy raw-COM path retained below as fallback, unreachable)
    try:
        import ctypes
        from ctypes import wintypes
        ole32 = ctypes.windll.ole32
        # CoInitializeEx (apartment threaded)
        hr = ole32.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
        # CLSID_CUIAutomation
        clsid = _guid_from_str("ff48dba4-60ef-4201-aa87-5410369549d9")
        iid = _guid_from_str("30cbe57d-d9d0-452a-ab13-7ac5ac4825ee")
        pUIA = ctypes.c_void_p()
        hr = ole32.CoCreateInstance(ctypes.byref(clsid), None, 1,
                                    ctypes.byref(iid), ctypes.byref(pUIA))
        if hr != 0 or not pUIA.value:
            ole32.CoUninitialize()
            return result
        # IUIAutomation vtable: GetRootElement is index 5 (after IUnknown 3 + CompareElements 1 + CompareRuntimeIds 1)
        # Actually: 0 QI,1 AddRef,2 Release,3 CompareElements,4 CompareRuntimeIds,5 GetRootElement
        vtbl = ctypes.cast(pUIA, ctypes.POINTER(ctypes.c_void_p)).value
        # read vtable pointer
        vtbl_ptr = ctypes.cast(pUIA.value, ctypes.POINTER(ctypes.c_void_p)).contents.value
        # GetRootElement: index 5
        GetRootElement = ctypes.CFUNCTYPE(ctypes.c_long, ctypes.c_void_p,
                                         ctypes.POINTER(ctypes.c_void_p))(vtbl_ptr[5])
        root = ctypes.c_void_p()
        hr = GetRootElement(pUIA.value, ctypes.byref(root))
        if hr != 0 or not root.value:
            # Release
            ctypes.CFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl_ptr[2])(pUIA.value)
            ole32.CoUninitialize()
            return result
        # CreateTrueCondition: index 13
        CreateTrueCondition = ctypes.CFUNCTYPE(ctypes.c_long, ctypes.c_void_p,
                                              ctypes.POINTER(ctypes.c_void_p))(vtbl_ptr[13])
        cond = ctypes.c_void_p()
        hr = CreateTrueCondition(pUIA.value, ctypes.byref(cond))
        if hr != 0 or not cond.value:
            ctypes.CFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(root_vtbl_placeholder := 0) if False else None
            # release root
            root_vtbl = ctypes.cast(root.value, ctypes.POINTER(ctypes.c_void_p)).contents.value
            ctypes.CFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(root_vtbl[2])(root.value)
            ctypes.CFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl_ptr[2])(pUIA.value)
            ole32.CoUninitialize()
            return result
        # FindAll on root: TreeScope_Children=2
        root_vtbl = ctypes.cast(root.value, ctypes.POINTER(ctypes.c_void_p)).contents.value
        # IUIAutomationElement::FindAll is index 6 (0 QI,1 AddRef,2 Release,3 SetFocus,4 GetRuntimeId,5 FindFirst,6 FindAll)
        FindAll = ctypes.CFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_int,
                                   ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(root_vtbl[6])
        arr = ctypes.c_void_p()
        hr = FindAll(root.value, 2, cond.value, ctypes.byref(arr))
        if hr != 0 or not arr.value:
            # cleanup
            arr_vtbl = None
            cond_vtbl = ctypes.cast(cond.value, ctypes.POINTER(ctypes.c_void_p)).contents.value
            ctypes.CFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(cond_vtbl[2])(cond.value)
            ctypes.CFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(root_vtbl[2])(root.value)
            ctypes.CFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl_ptr[2])(pUIA.value)
            ole32.CoUninitialize()
            return result
        # Get array length
        arr_vtbl = ctypes.cast(arr.value, ctypes.POINTER(ctypes.c_void_p)).contents.value
        # IUIAutomationElementArray: 0 QI,1 AddRef,2 Release,3 get_Length,4 GetElement
        get_Length = ctypes.CFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int))(arr_vtbl[3])
        length = ctypes.c_int(0)
        get_Length(arr.value, ctypes.byref(length))
        GetElement = ctypes.CFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_int,
                                      ctypes.POINTER(ctypes.c_void_p))(arr_vtbl[4])
        # GetCurrentPropertyValue: IUIAutomationElement index 10
        # property id 30003 = ProcessId, 30005 = Name
        for i in range(length.value):
            elem = ctypes.c_void_p()
            hr = GetElement(arr.value, i, ctypes.byref(elem))
            if hr != 0 or not elem.value:
                continue
            elem_vtbl = ctypes.cast(elem.value, ctypes.POINTER(ctypes.c_void_p)).contents.value
            GetCurrentPropertyValue = ctypes.CFUNCTYPE(ctypes.c_long, ctypes.c_void_p,
                                                      ctypes.c_int, ctypes.c_void_p)(elem_vtbl[10])
            # VARIANT: 16 bytes; vt at 0, value at 8 for VT_I4
            class VARIANT(ctypes.Structure):
                _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort),
                            ("r2", ctypes.c_ushort), ("r3", ctypes.c_ushort),
                            ("val", ctypes.c_longlong)]
            v = VARIANT()
            hr = GetCurrentPropertyValue(elem.value, 30003, ctypes.byref(v))
            pid = v.val if (hr == 0 and v.vt == 3) else None  # VT_I4=3
            # Name property (30005) -> VT_BSTR=8; value is pointer to BSTR
            v2 = VARIANT()
            hr2 = GetCurrentPropertyValue(elem.value, 30005, ctypes.byref(v2))
            name = None
            if hr2 == 0 and v2.vt == 8 and v2.val:
                try:
                    name = ctypes.wstring_at(v2.val)
                except Exception:
                    name = None
            if pid is not None:
                result.append({"pid": int(pid), "name": name, "source": "uia"})
            # release elem
            ctypes.CFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(elem_vtbl[2])(elem.value)
        # cleanup
        ctypes.CFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(arr_vtbl[2])(arr.value)
        cond_vtbl = ctypes.cast(cond.value, ctypes.POINTER(ctypes.c_void_p)).contents.value
        ctypes.CFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(cond_vtbl[2])(cond.value)
        ctypes.CFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(root_vtbl[2])(root.value)
        ctypes.CFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl_ptr[2])(pUIA.value)
        ole32.CoUninitialize()
    except Exception as e:
        result.append({"error": str(e), "source": "uia"})
    return result


# --- Custom hand: launches T3ProofTarget, distinct screenshot paths ---
class Run4Hand(gd.OsalGuiHand):
    """Hand for run 4: spawns the test-owned T3ProofTarget fixture."""

    def __init__(self, *, sleep=None, frame_counter=None, started_at=None,
                 pre_launch_pids=None):
        super().__init__(sleep=sleep)
        self._frame_counter = frame_counter or [0]
        self._spawned_proc = None
        self._spawned_pid = None
        self._parent_pid = None
        self._started_at = started_at if started_at is not None else time.time()
        self._pre_launch_pids = list(pre_launch_pids or [])
        self._close_mechanism = None
        self._close_pid = None
        self._close_ok = None

    def launch(self, app):
        # T1 OWNERSHIP ASSERTION: the spawned process must be created after
        # this run's own started_at, and its parent chain must reach this
        # runner. A process that existed before started_at is never adopted.
        started_ft = _started_filetime(self._started_at)
        proc = subprocess.Popen(
            [PYTHON, FIXTURE_PATH],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL)
        self._spawned_proc = proc
        self._spawned_pid = proc.pid
        # (2) GATE: stale membership check must gate, not be post-dispatch.
        if proc.pid in self._pre_launch_pids:
            self._terminate_proc()
            return None, ("STALE-SESSION: spawned pid %d was in pre-launch listing (stale membership)"
                          % proc.pid)
        ev = osal.process_evidence(proc.pid)
        if ev is None:
            self._terminate_proc()
            return None, "STALE-SESSION: spawned process identity unprovable"
        created = 0
        ident = ev.get("identity", "")
        if isinstance(ident, str) and ident.startswith("windows:"):
            try:
                created = int(ident.split(":", 1)[1])
            except ValueError:
                created = 0
        # F4 cure: an unreadable creation record (created==0) must NOT pass;
        # ownership is unprovable, so refuse rather than adopt.
        if (not created) or created < started_ft:
            self._terminate_proc()
            return None, ("STALE-SESSION: spawned pid %d creation unprovable or before run started_at "
                          "(created=%d, started=%d)" % (proc.pid, created, started_ft))
        ppid = _parent_pid(proc.pid)
        self._parent_pid = ppid
        # F4 cure: an unreadable parent (ppid is None) must NOT pass.
        if ppid is None or ppid not in (os.getpid(), os.getppid()):
            self._terminate_proc()
            return None, ("STALE-SESSION: spawned pid %d parent unprovable or not reaching runner %d (ppid=%s)"
                          % (proc.pid, os.getpid(), ppid))
        # Wait for window to appear
        deadline = time.time() + 10
        hwnd = None
        while time.time() < deadline:
            @ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
            def cb(h, lp):
                nonlocal hwnd
                buf = ctypes.create_unicode_buffer(128)
                user32.GetClassNameW(h, buf, 128)
                if buf.value == "T3ProofTarget":
                    pid = wt.DWORD()
                    user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
                    if pid.value == proc.pid:
                        title_buf = ctypes.create_unicode_buffer(256)
                        user32.GetWindowTextW(h, title_buf, 256)
                        if title_buf.value:
                            hwnd = int(h)
                return True
            user32.EnumWindows(cb, 0)
            if hwnd:
                break
            time.sleep(0.3)
        if hwnd is None:
            self._terminate_proc()
            return None, "T3ProofTarget window did not appear"
        # Bring to foreground
        user32.SetForegroundWindow(hwnd)
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        time.sleep(1)
        return {"app": app, "argv": [PYTHON, FIXTURE_PATH], "pid": proc.pid}, ""

    def _terminate_proc(self):
        if self._spawned_proc is not None and self._spawned_proc.poll() is None:
            try:
                self._spawned_proc.terminate()
                self._spawned_proc.wait(timeout=5)
            except Exception:
                try:
                    self._spawned_proc.kill()
                except Exception:
                    pass

    def screenshot(self):
        # Distinct path per checkpoint
        self._frame_counter[0] += 1
        n = self._frame_counter[0]
        path = os.path.join(EVIDENCE_DIR, "frame_%d.png" % n)
        # Use osal.capture_screen with DRIVER_SCREEN_OUT set
        os.environ["DRIVER_SCREEN_OUT"] = path
        return osal.capture_screen()

    def locate(self, app):
        # Find the fixture's window, force it to the foreground, and bind
        # the target to its process (not whatever window happens to be front).
        wins = find_windows_by_class("T3ProofTarget")
        owned = [w for w in wins if w["pid"] == self._spawned_pid]
        if not owned:
            return None, "T3ProofTarget window not found for spawned pid %s" % self._spawned_pid
        hwnd = owned[0]["hwnd"]
        try:
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            user32.SetForegroundWindow(hwnd)
        except Exception:
            pass
        time.sleep(0.8)
        # retry focus once
        fg = user32.GetForegroundWindow()
        if fg != hwnd:
            try:
                user32.ShowWindow(hwnd, 5)  # SW_SHOW
                user32.SetForegroundWindow(hwnd)
            except Exception:
                pass
            time.sleep(0.8)
        self._target = osal.foreground_window_process()
        if self._target is None or self._target.get("pid") != self._spawned_pid:
            return None, ("could not bind foreground to spawned pid %s (got %s)"
                          % (self._spawned_pid, self._target))
        # A1 cure: own-child verification at bind (parent chain + pid match)
        if not self._is_own_child(self._target.get("pid")):
            return None, ("locate: foreground pid %s is not this run's own child (spawned=%s)"
                          % (self._target.get("pid"), self._spawned_pid))
        # A3 cure: stale-membership gates bind
        if self._spawned_pid in (self._pre_launch_pids or []):
            return None, ("STALE-SESSION at bind: spawned pid %s in pre-launch listing"
                          % self._spawned_pid)
        wins2 = find_windows_by_class("T3ProofTarget")
        owned2 = [w for w in wins2 if w["pid"] == self._spawned_pid]
        fields = {"foreground_app": "python", "window_title": owned2[0]["title"] if owned2 else "T3 Proof Target"}
        return fields, ""

    def open_save_dialog(self):
        # The fixture opens its Save As dialog via the Save button, not
        # Ctrl+S, so trigger it by posting WM_COMMAND (ID_SAVE_BTN=100)
        # to the fixture's main window; PostMessage is non-blocking so the
        # modal GetSaveFileNameW runs in the fixture's own thread.
        wins = find_windows_by_class("T3ProofTarget")
        owned = [w for w in wins if w["pid"] == self._spawned_pid]
        if not owned:
            return False, "T3ProofTarget window not found for spawned pid %s" % self._spawned_pid
        hwnd = owned[0]["hwnd"]
        WM_COMMAND = 0x0111
        ID_SAVE_BTN = 100
        try:
            ctypes.windll.user32.PostMessageW(hwnd, WM_COMMAND, ID_SAVE_BTN, 0)
        except Exception as e:
            return False, "PostMessage failed: %s" % e
        return True, ""


    def _is_own_child(self, pid):
        # (F2/F4 cure) Own-child check: pid must equal this run's spawned pid
        # AND its parent chain must reach this runner. A pid that merely
        # matches the spawned pid but whose parent is foreign is not adopted.
        try:
            if pid is None or self._spawned_pid is None:
                return False
            if int(pid) != int(self._spawned_pid):
                return False
            ppid = _parent_pid(int(pid))
            if ppid is None or ppid not in (os.getpid(), os.getppid()):
                return False
            return True
        except (TypeError, ValueError):
            return False

    def _close_confirmed(self, before):
        # True only when this run's own spawned process/window is gone.
        time.sleep(1.0)
        try:
            if self._spawned_pid is None:
                return False
            if not osal.pid_alive(self._spawned_pid):
                return True
            wins = find_windows_by_class("T3ProofTarget")
            owned = [w for w in wins if w.get("pid") == self._spawned_pid]
            return len(owned) == 0
        except Exception:
            return False

    def close_app(self):
        # T3 CLOSE-MECHANISM DECLARATION: declare mechanism, name pid,
        # report ok=False whenever the gesture did not land. Termination
        # fallback acts ONLY on this run's own spawned child; a foreign
        # foreground pid is never terminated.
        # (1) GATE: own_child + readable foreground identity must be verified
        # BEFORE the gesture is sent. No gesture on foreign/unreadable pid.
        self._close_mechanism = None
        self._close_ok = None
        before = osal.foreground_window_process()
        pid = before.get("pid") if isinstance(before, dict) else None
        self._close_pid = pid
        # Gate 1a: readable foreground identity required.
        if before is None or pid is None:
            self._close_mechanism = "refused_no_identity"
            self._close_ok = False
            return False, "mechanism=refused_no_identity: no readable foreground identity; gesture NOT sent"
        own_child = self._is_own_child(pid)
        # Gate 1b: own-child required before gesture.
        if not own_child:
            self._close_mechanism = "refused_foreign_pid"
            self._close_ok = False
            return False, ("mechanism=refused_foreign_pid pid=%s (not this run's child %s): gesture NOT sent"
                          % (pid, self._spawned_pid))
        # Now send the gesture (gated).
        ok, detail = osal.send_input("key", value="alt+f4")
        if not ok:
            self._close_mechanism = "gesture_refused"
            # (F2 cure) Re-verify own-child at termination time; the foreground
            # may have changed between the gesture and this fallback.
            if not self._is_own_child(pid):
                self._close_mechanism = "refused_foreign_pid_at_termination"
                self._close_ok = False
                return False, ("mechanism=refused_foreign_pid_at_termination pid=%s "
                              "(not this run's child %s): termination NOT taken"
                              % (pid, self._spawned_pid))
            outcome, why = osal.terminate_guarded(pid, evidence=before)
            if outcome == "terminated":
                self._close_mechanism = "termination"
                self._close_ok = False
                self._terminate_proc()
                return False, "mechanism=termination pid=%s: gesture refused; %s" % (pid, why)
            self._close_mechanism = "none"
            self._close_ok = False
            return False, "mechanism=gesture_refused pid=%s: %s" % (pid, detail)
        if self._close_confirmed(before):
            self._close_mechanism = "gesture"
            self._close_ok = True
            return True, ("%s; window confirmed gone" % detail) if detail else "window confirmed gone"
        # gesture did not land; termination only on own child (already gated)
        # (F2 cure) Re-verify own-child at termination time.
        if not self._is_own_child(pid):
            self._close_mechanism = "refused_foreign_pid_at_termination"
            self._close_ok = False
            return False, ("mechanism=refused_foreign_pid_at_termination pid=%s "
                          "(not this run's child %s): termination NOT taken"
                          % (pid, self._spawned_pid))
        outcome, why = osal.terminate_guarded(pid, evidence=before)
        if outcome == "terminated":
            self._close_mechanism = "termination"
            self._close_ok = False
            self._terminate_proc()
            return False, "mechanism=termination pid=%s: close gesture did not land; %s" % (pid, why)
        self._close_mechanism = "none"
        self._close_ok = False
        return False, "mechanism=none pid=%s: close gesture did not land; termination not taken (%s): %s" % (pid, outcome, why)

# --- Helpers ---
def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()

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

def _main_body():
    started_at = time.time()
    started_at_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started_at))
    # F1 cure: audited runner hash may be supplied by the executor (from the
    # Verification audit of the exact live commit) via env or --audited-hash.
    # The runner verifies its own bytes against it and fails closed on mismatch.
    audited_hash = os.environ.get("AUDITED_RUNNER_HASH")
    commit_sha = os.environ.get("AUDITED_COMMIT")
    _i = 1
    while _i < len(sys.argv):
        if sys.argv[_i] == "--audited-hash" and _i + 1 < len(sys.argv):
            audited_hash = sys.argv[_i + 1]
            _i += 2
            continue
        if sys.argv[_i] == "--commit" and _i + 1 < len(sys.argv):
            commit_sha = sys.argv[_i + 1]
            _i += 2
            continue
        _i += 1
    pin_ok, pin_actual = _verify_harness_pin()
    os.makedirs(EVIDENCE_DIR, exist_ok=True)
    # driver.jsonl is append-only; never truncate it here (F2 line must survive).
    try:
        open(os.path.join(EVIDENCE_DIR, "driver.jsonl"), "a").close()
    except OSError:
        pass
    # F-B: provenance that outlives the run — copy the materialised runner
    # (this file, running from %TEMP%) into the evidence dir before the
    # launcher deletes it.
    MATERIALIZED_RUNNER_PATH = os.path.join(EVIDENCE_DIR, "materialized_runner.py")
    try:
        import shutil
        shutil.copyfile(os.path.abspath(__file__), MATERIALIZED_RUNNER_PATH)
    except OSError:
        MATERIALIZED_RUNNER_PATH = os.path.abspath(__file__)

    open_state = None
    close_state = None
    absence_recheck_record = None

    def _build_absence_recheck():
        return {
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "target_file": TARGET_FILE,
            "absent_before_exec": not os.path.exists(TARGET_FILE),
            "method": "READ (os.path.exists) immediately before execution window, no deletion or production",
        }

    def _emit_absence(rec):
        nonlocal absence_recheck_record
        if absence_recheck_record is None:
            absence_recheck_record = rec
        _ABSENCE_STATE["record"] = absence_recheck_record
        # Best-effort I/O: never raise out of the emission path.
        try:
            os.makedirs(EVIDENCE_DIR, exist_ok=True)
            with open(os.path.join(EVIDENCE_DIR, "absence_recheck.json"), "w") as f:
                json.dump(absence_recheck_record, f, indent=2)
            with open(os.path.join(EVIDENCE_DIR, "driver.jsonl"), "a") as f:
                f.write(json.dumps({"absence_recheck": absence_recheck_record}) + "\n")
            _ABSENCE_STATE["emitted"] = True
        except OSError as e:
            print("EMIT FAILED (best-effort): %s" % e, flush=True)

    if not pin_ok:
        print("ABORT: harness pin mismatch expected=%s got=%s" % (PIN, pin_actual), flush=True)
        return 1

    # --- Pre-run absence READ (no deletion, no production) ---
    absent_before = not os.path.exists(TARGET_FILE)
    absence_record = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "target_file": TARGET_FILE,
        "absent_before_run": absent_before,
        "method": "READ (os.path.exists), no deletion or production",
    }
    with open(os.path.join(EVIDENCE_DIR, "pre_run_absence.json"), "w") as f:
        json.dump(absence_record, f, indent=2)
    print("[pre_run_absence] ts=%s absent=%s" % (absence_record["timestamp"], absent_before), flush=True)

    if not absent_before:
        print("ABORT: target file already exists (absence READ failed)", flush=True)
        return 1

    # --- Hashes (re-read from files at runtime) ---
    runner_hash = sha256_file(os.path.abspath(__file__))
    # F1 cure: FAIL CLOSED. A missing expected (audited) hash refuses before
    # enablement; the match record is written only from an actual comparison.
    if audited_hash is None:
        print("ABORT: audited runner hash not supplied (F1 fail-closed)", flush=True)
        return 1
    if runner_hash != audited_hash:
        print("ABORT: runner hash %s != audited hash %s (F1)" % (runner_hash, audited_hash), flush=True)
        return 1
    # F-A successor: commit SHA required; attestation AND fixture are materialised
    # from the COMMIT OBJECT, never from the worktree.
    if commit_sha is None:
        print("ABORT: commit SHA not supplied (F-A successor)", flush=True)
        return 1
    try:
        subprocess.check_call(
            ["git", "-C", DUV_ROOT, "cat-file", "-e", "%s^{commit}" % commit_sha],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except subprocess.CalledProcessError:
        print("ABORT: commit %s not found (F-A)" % commit_sha, flush=True)
        return 1
    # Materialise attestation from commit object (raw bytes, no EOL transform).
    attestation_raw = None
    try:
        attestation_raw = subprocess.check_output(
            ["git", "-C", DUV_ROOT, "cat-file", "-p", "%s:audit_attestation.json" % commit_sha],
            stderr=subprocess.STDOUT)
    except subprocess.CalledProcessError as e:
        print("ABORT: attestation missing in commit %s: %s" % (commit_sha, e.output.decode("utf-8", "replace")), flush=True)
        return 1
    # endswith terminator check: committed blob must end with the JSON terminator.
    if not attestation_raw.endswith(b"}"):
        print("ABORT: attestation blob does not end with terminator '}' (F-A)", flush=True)
        return 1
    if b"\r\n" in attestation_raw:
        print("ABORT: attestation blob contains CRLF (F-A)", flush=True)
        return 1
    try:
        attestation = json.loads(attestation_raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        print("ABORT: attestation unreadable: %s" % e, flush=True)
        return 1
    # Materialise fixture from commit object (raw bytes).
    fixture_raw = None
    try:
        fixture_raw = subprocess.check_output(
            ["git", "-C", DUV_ROOT, "cat-file", "-p", "%s:test_t3_target_app.py" % commit_sha],
            stderr=subprocess.STDOUT)
    except subprocess.CalledProcessError as e:
        print("ABORT: fixture missing in commit %s: %s" % (commit_sha, e.output.decode("utf-8", "replace")), flush=True)
        return 1
    fixture_hash = hashlib.sha256(fixture_raw).hexdigest()
    # Write materialised fixture to a temp path preserving its basename so the
    # target-image census (command line contains test_t3_target_app.py) still matches.
    global FIXTURE_PATH
    import tempfile as _tf
    _fix_dir = _tf.mkdtemp(prefix="t3_fixture_")
    FIXTURE_PATH = os.path.join(_fix_dir, "test_t3_target_app.py")
    with open(FIXTURE_PATH, "wb") as _f:
        _f.write(fixture_raw)
    # Re-read the materialized fixture in binary; refuse unless its sha256
    # equals the attestation's fixture_sha256 (catches write/disk drift).
    try:
        with open(FIXTURE_PATH, "rb") as _f:
            _materialized_fixture = _f.read()
    except OSError as _e:
        print("ABORT: cannot re-read materialized fixture: %s" % _e, flush=True)
        return 1
    _materialized_fixture_hash = hashlib.sha256(_materialized_fixture).hexdigest()
    if _materialized_fixture_hash != attestation.get("fixture_sha256"):
        print("ABORT: materialized fixture hash %s != attestation %s (F-A)" % (
            _materialized_fixture_hash, attestation.get("fixture_sha256")), flush=True)
        return 1
    if attestation.get("runner_blob_sha256") != runner_hash:
        print("ABORT: runner hash %s != attestation %s (F-A)" % (runner_hash, attestation.get("runner_blob_sha256")), flush=True)
        return 1
    if attestation.get("fixture_sha256") != fixture_hash:
        print("ABORT: fixture hash %s != attestation %s (F-A)" % (fixture_hash, attestation.get("fixture_sha256")), flush=True)
        return 1

    hashes_record = {
        "runner": runner_hash,
        "fixture": fixture_hash,
        "runner_path": MATERIALIZED_RUNNER_PATH,
        "fixture_path": FIXTURE_PATH,
        "harness_root": HARNESS_ROOT,
        "harness_pin_expected": PIN,
        "harness_pin_actual": pin_actual,
        "harness_pin_ok": pin_ok,
        "audited_runner_hash": audited_hash,
        "runner_hash_matches_audited": runner_hash == audited_hash,
        "attestation_b64": base64.b64encode(attestation_raw).decode("ascii"),
        "attestation_sha256": hashlib.sha256(attestation_raw).hexdigest(),
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    with open(os.path.join(EVIDENCE_DIR, "runner_fixture_hashes.json"), "w") as f:
        json.dump(hashes_record, f, indent=2)
    print("[hashes] runner=%s... fixture=%s..." % (runner_hash[:16], fixture_hash[:16]), flush=True)

    # --- Enablement open (validated) ---
    try:
        try:
            open_state = control_open()
            print("[enablement_open] enabled=true", flush=True)
        except (ValueError, RuntimeError) as e:
            print("ABORT: control plane validation failed: %s" % e, flush=True)
            return 1

        # --- T2 STALE-SESSION PROBE: pre-launch listing of target image (READ only) ---
        pre_launch_listing = _enumerate_fixture_processes()
        pre_launch_capture = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        pre_launch_record = {
            "capture_time": pre_launch_capture,
            "started_at": started_at_iso,
            "target_image_set": "fixture process set (test_t3_target_app.py / T3ProofTarget)",
            "processes": pre_launch_listing,
            "count": len(pre_launch_listing),
            "method": "READ (EnumProcesses + process_evidence + EnumWindows), no mutation",
        }
        with open(os.path.join(EVIDENCE_DIR, "pre_launch_process_listing.json"), "w") as f:
            json.dump(pre_launch_record, f, indent=2)
        print("[pre_launch_listing] ts=%s count=%d" % (pre_launch_capture, len(pre_launch_listing)), flush=True)

        # T1: a pre-existing process of the target image forces STALE-SESSION refusal
        if pre_launch_listing:
            print("ABORT: STALE-SESSION: pre-existing fixture process(es) present: %s" %
                  [p["pid"] for p in pre_launch_listing], flush=True)
            absence_recheck_record = _build_absence_recheck()
            _emit_absence(absence_recheck_record)
            # write a minimal discharge record for the refusal
            refusal_discharge = {
                "schema": "t3-run4@1",
                "verdict": "STALE-SESSION",
                "reason": "pre-existing fixture process present before launch",
                "pre_existing_pids": [p["pid"] for p in pre_launch_listing],
                "started_at": started_at_iso,
                "pre_launch_listing": pre_launch_record,
                "pin": PIN,
                "absence_recheck": absence_recheck_record,
            }
            with open(os.path.join(EVIDENCE_DIR, "discharge_record.json"), "w") as f:
                json.dump(refusal_discharge, f, indent=2)
            control_close()
            return 1

        # --- Parse plan ---
        plan = gd.parse_gui_task({
            "app": "t3proof",
            "text": TARGET_TEXT,
            "save_as": TARGET_FILE,
            "close_app": True,
        })

        # --- Absence re-check IMMEDIATELY before execution window (per iteration) ---
        absent_before_exec = not os.path.exists(TARGET_FILE)
        absence_recheck_record = {
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "target_file": TARGET_FILE,
            "absent_before_exec": absent_before_exec,
            "method": "READ (os.path.exists) immediately before execution window, no deletion or production",
        }
        _emit_absence(absence_recheck_record)
        if not absent_before_exec:
            print("ABORT: target file exists immediately before execution window (stale baseline)", flush=True)
            control_close()
            return 1
        print("[absence_recheck] ts=%s immediately before execution: absent=%s" % (absence_recheck_record["timestamp"], absent_before_exec), flush=True)

        # --- Run gui_dispatch ---
        hand = Run4Hand(started_at=started_at,
                        pre_launch_pids=[p["pid"] for p in pre_launch_listing])
        record = gd.run_gui_task(plan, hand=hand, clock=time.time)
        record["absence_recheck"] = absence_recheck_record

        # Write driver.jsonl (the discharge record) — append so the pre-execution
        # absence-recheck line emitted earlier survives (mode "a", not "w").
        with open(os.path.join(EVIDENCE_DIR, "driver.jsonl"), "a") as f:
            f.write(json.dumps(record) + "\n")
        print("[run_gui_task] verdict=%s steps=%s" % (record["verdict"], record["steps"]), flush=True)

        # --- Identity capture (T1: use spawned pid, re-check at bind) ---
        identity = None
        spawned_pid = hand._spawned_pid
        parent_pid = hand._parent_pid
        # Re-check at bind: spawned pid must not be in pre-launch listing
        pre_pids = [p["pid"] for p in pre_launch_listing]
        stale_at_bind = spawned_pid in pre_pids
        # A3 cure: stale-membership gates the dispatch verdict, not only exit code
        if stale_at_bind:
            record["verdict"] = "STALE-SESSION"
        if spawned_pid is not None and not stale_at_bind:
            identity = osal.process_evidence(spawned_pid)
        print("[identity] spawned_pid=%s parent_pid=%s stale_at_bind=%s identity=%s" %
              (spawned_pid, parent_pid, stale_at_bind, identity), flush=True)

        # --- Post-run census (T4: whole launch chain + bound identity) ---
        census_ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        time.sleep(1)  # allow cleanup to settle
        orphan_wins = find_windows_by_class("T3ProofTarget")
        spawned_pid_known = spawned_pid is not None
        orphan_proc_alive = False
        if spawned_pid_known:
            orphan_proc_alive = osal.pid_alive(spawned_pid)
        # (3) launch chain: enumerated descendants of runner + spawned, plus window owners
        chain_pids = []
        for p in (os.getpid(), parent_pid, spawned_pid):
            if p is not None and p not in chain_pids:
                chain_pids.append(p)
        # enumerated descendants (not just PID list + window owners)
        for root in (os.getpid(), spawned_pid):
            if root is None:
                continue
            for d in _enumerate_descendants(root):
                if d not in chain_pids:
                    chain_pids.append(d)
        # include any T3ProofTarget window owners
        for w in orphan_wins:
            if w["pid"] not in chain_pids:
                chain_pids.append(w["pid"])
        # (3a) independent UIA census (top-level windows via COM)
        uia_census = _uia_top_level_census()
        uia_pids = [e.get("pid") for e in uia_census if isinstance(e, dict) and e.get("pid") is not None]
        for p in uia_pids:
            if p not in chain_pids:
                chain_pids.append(p)
        launch_chain = []
        for p in chain_pids:
            wcount = sum(1 for w in orphan_wins if w["pid"] == p)
            role = "runner" if p == os.getpid() else ("parent" if p == parent_pid else ("spawned" if p == spawned_pid else "window_owner"))
            launch_chain.append({
                "pid": p,
                "role": role,
                "alive": osal.pid_alive(p),
                "window_count": wcount,
                "identity": (osal.process_evidence(p) or {}).get("identity") if osal.pid_alive(p) else None,
            })
        # A2 cure: fail closed on UIA error and surviving descendants
        uia_ok = True
        for entry in uia_census:
            if isinstance(entry, dict) and "error" in entry:
                uia_ok = False
                break
        surviving_descendants = []
        if spawned_pid is not None:
            for d in _enumerate_descendants(spawned_pid):
                if osal.pid_alive(d):
                    surviving_descendants.append(d)
        census_ok = (spawned_pid_known and len(orphan_wins) == 0 and not orphan_proc_alive
                     and uia_ok and len(surviving_descendants) == 0)
        census_record = {
            "capture_time": census_ts,
            "target_pid": spawned_pid,
            "spawned_pid_known": spawned_pid_known,
            "parent_pid": parent_pid,
            "runner_pid": os.getpid(),
            "launch_chain": launch_chain,
            "orphan_windows": orphan_wins,
            "orphan_proc_alive": orphan_proc_alive,
            "zero_orphan": census_ok,
            "enumerated_descendants": _enumerate_descendants(os.getpid()) if os.getpid() else [],
            "surviving_descendants": surviving_descendants,
            "uia_ok": uia_ok,
            "uia_census": uia_census,
            "uia_pid_count": len(uia_pids),
            "note": "census of bound identity alone is insufficient; whole launch chain reported; descendants enumerated; UIA independent census included",
        }
        with open(os.path.join(EVIDENCE_DIR, "zero_orphan_census.json"), "w") as f:
            json.dump(census_record, f, indent=2)
        print("[census] ts=%s orphan_windows=%d orphan_proc_alive=%s zero_orphan=%s" % (
            census_ts, len(orphan_wins), orphan_proc_alive, census_ok), flush=True)

    finally:
        try:
            close_state = control_close()
        except (ValueError, RuntimeError) as e:
            print("[enablement_close] validation failed: %s" % e, flush=True)
            close_state = {"enabled": None, "error": str(e)}
        print("[enablement_close] enabled=false", flush=True)

    # --- Discharge record ---
    saved = record["verdict"] == gd.VERDICT_COMPLETED
    all_ok = all(s["ok"] for s in record["steps"])
    discharge = {
        "schema": "t3-run4@1",
        "pin": PIN,
        "target_app": FIXTURE_PATH,
        "target_class": "T3ProofTarget",
        "target_text": TARGET_TEXT,
        "target_file": TARGET_FILE,
        "started_at": started_at_iso,
        "started_at_unix": started_at,
        "gui_dispatch_steps": [s["step"] for s in record["steps"]],
        "saved": saved,
        "all_steps_ok": all_ok,
        "verdict": record["verdict"],
        "identity": identity,
        "spawned_pid": spawned_pid,
        "parent_pid": parent_pid,
        "runner_pid": os.getpid(),
        "stale_at_bind": stale_at_bind,
        "pre_launch_listing": pre_launch_record,
        "close_mechanism": hand._close_mechanism,
        "close_pid": hand._close_pid,
        "close_ok": hand._close_ok,
        "zero_orphan": census_ok,
        "orphan_windows": orphan_wins,
        "orphan_proc_alive": orphan_proc_alive,
        "uia_census": census_record.get("uia_census"),
        "uia_pid_count": census_record.get("uia_pid_count"),
        "enumerated_descendants": census_record.get("enumerated_descendants"),
        "surviving_descendants": census_record.get("surviving_descendants"),
        "uia_ok": census_record.get("uia_ok"),
        "launch_chain": census_record.get("launch_chain"),
        "screenshots": record.get("screenshots", []),
        "input": record.get("input", []),
        "control_open": open_state,
        "control_close": close_state,
        "control_binding": {
            # NOTE: open_root_bound is a tautology on any run reaching here,
            # because control_open() already raises on root mismatch (and the
            # abort at that point returns 1). Reported for completeness, not as
            # an independent guard.
            "open_root_bound": os.path.normpath(str((open_state or {}).get("root"))).casefold() == os.path.normpath(PINNED_HARNESS_ROOT).casefold() if isinstance(open_state, dict) and (open_state or {}).get("root") is not None else False,
            "open_head_bound": (open_state or {}).get("head") == PIN if isinstance(open_state, dict) else False,
            # close leg: fail closed when the close plane cannot prove the bind
            # (rootless close_state => False).
            "close_root_bound": os.path.normpath(str((close_state or {}).get("root"))).casefold() == os.path.normpath(PINNED_HARNESS_ROOT).casefold() if isinstance(close_state, dict) and (close_state or {}).get("root") is not None else False,
            "close_head_bound": (close_state or {}).get("head") == PIN if isinstance(close_state, dict) else False,
            "open_state_is_bound_not_literal": isinstance(open_state, dict) and "root" in open_state and "head" in open_state,
            "close_state_is_bound_not_literal": isinstance(close_state, dict) and "root" in close_state and "head" in close_state,
        },
        "runner_hash": runner_hash,
        "attestation_b64": base64.b64encode(attestation_raw).decode("ascii"),
        "attestation_sha256": hashlib.sha256(attestation_raw).hexdigest(),
        "fixture_hash": fixture_hash,
        "pre_run_absence": absence_record,
        "absence_recheck": absence_recheck_record,
        "audited_runner_hash": audited_hash,
        "runner_hash_matches_audited": runner_hash == audited_hash,
        "zero_orphan_census": census_record,
        "t1_ownership_assertion": "bind/terminate only process created after started_at whose parent chain reaches runner; pre-existing => STALE-SESSION",
        "t2_stale_session_probe": "pre-launch listing filed; re-checked at bind",
        "t3_close_mechanism": "mechanism declared, pid named, ok:false on missed gesture, termination never reported as graceful close",
        "t4_census_scope": "whole launch chain + bound identity, each pid separately, orphans reported never claimed zero",
    }
    with open(os.path.join(EVIDENCE_DIR, "discharge_record.json"), "w") as f:
        json.dump(discharge, f, indent=2)

    # --- Pin/window record ---
    pin_window = {
        "pin": PIN,
        "window": {"class": "T3ProofTarget", "title": "T3 Proof Target - %d" % spawned_pid if spawned_pid else None, "pid": spawned_pid},
        "target_file": TARGET_FILE,
        "target_file_absent_beforehand": absent_before,
    }
    with open(os.path.join(EVIDENCE_DIR, "pin_window.json"), "w") as f:
        json.dump(pin_window, f, indent=2)

    # --- Control state pair ---
    with open(os.path.join(EVIDENCE_DIR, "control_plane_state_pair.json"), "w") as f:
        json.dump({"open": open_state, "close": close_state}, f, indent=2)

    print("\nVERDICT: %s all_steps_ok=%s saved=%s zero_orphan=%s" % (
        discharge["verdict"], all_ok, saved, census_ok), flush=True)
    print("Steps: %s" % [s["step"] for s in record["steps"]], flush=True)

    # (2) stale_at_bind gates success
    _cb = discharge.get("control_binding", {})
    control_binding_ok = bool(_cb.get("open_root_bound") and _cb.get("open_head_bound")
                            and _cb.get("close_root_bound") and _cb.get("close_head_bound"))
    return 0 if (saved and all_ok and census_ok and not stale_at_bind and control_binding_ok) else 1

def main():
    # Outer guard (F2): ensure the absence-recheck record is emitted on every
    # exit path, including aborts, even if _main_body returned early.
    try:
        return _main_body()
    finally:
        rec = _ABSENCE_STATE.get("record")
        if rec is None:
            rec = {
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "target_file": TARGET_FILE,
                "absent_before_exec": not os.path.exists(TARGET_FILE),
                "method": "READ (os.path.exists) ... outer-guard emission",
            }
            _ABSENCE_STATE["record"] = rec
        if not _ABSENCE_STATE.get("emitted"):
            # Best-effort: never let the guard's own I/O replace the run's
            # record or raise out of finally.
            try:
                os.makedirs(EVIDENCE_DIR, exist_ok=True)
                with open(os.path.join(EVIDENCE_DIR, "absence_recheck.json"), "w") as f:
                    json.dump(rec, f, indent=2)
                with open(os.path.join(EVIDENCE_DIR, "driver.jsonl"), "a") as f:
                    f.write(json.dumps({"absence_recheck": rec}) + "\n")
                _ABSENCE_STATE["emitted"] = True
            except OSError as e:
                print("GUARD EMIT FAILED (best-effort, run record preserved): %s" % e, flush=True)


if __name__ == "__main__":
    sys.exit(main())